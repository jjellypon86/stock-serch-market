"""
GitHub Actions에서 평일 장마감 후 실행하는 무인 스캔 스크립트.
scanner.py/sheets.py는 Streamlit 앱 전용이 아니라 순수 함수 위주라 그대로 재사용한다.
st.* 호출(progress/warning)은 ScriptRunContext 없이 실행돼도 경고만 찍고 무시되므로
Streamlit 서버 없이 `python scripts/daily_scan.py`로 직접 실행 가능.

필요한 환경: .streamlit/secrets.toml (워크플로에서 STREAMLIT_SECRETS_TOML 시크릿으로 생성)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notify import send_telegram
from paper import save_paper_signals, scan_lowvol_trend, update_paper_results
from scanner import scan_day_trading
from sheets import is_configured, save_scan_results, update_results
from utils import get_last_trading_date

MARKETS = ["KOSPI", "KOSDAQ"]


def main() -> None:
    if not is_configured():
        print("[daily_scan] gcp_service_account 시크릿이 설정되지 않았습니다. 중단.")
        sys.exit(1)

    date = get_last_trading_date()
    print(f"[daily_scan] 기준일: {date}")

    failures: list[str] = []
    pullback_lines: list[str] = []  # 텔레그램(비공개)에만 쓰는 눌림목 후보 요약
    paper_saved = 0
    paper_judged = 0
    already_done = False  # 오늘 이미 앞선 실행이 기록했는지 — 텔레그램 요약 중복 방지

    for market in MARKETS:
        print(f"[daily_scan] {market} 단기 스캔 시작...")
        try:
            df = scan_day_trading(date, market)
        except Exception as e:
            print(f"[daily_scan] {market} 스캔 실패: {e}")
            failures.append(market)
            continue

        if df.empty:
            print(f"[daily_scan] {market}: 후보 없음")
            continue

        pullback_lines += [
            f"- {r['name']}({r['ticker']}) 진입 {int(r['buy_price']):,} / 목표 {int(r['take_profit']):,} / 손절 {int(r['stop_loss']):,}"
            for _, r in df.iterrows()
        ]
        ok, err, saved, skipped = save_scan_results(df, "day", market, date)
        if ok:
            print(f"[daily_scan] {market}: {saved}건 저장, {skipped}건 중복 스킵")
        else:
            print(f"[daily_scan] {market} 저장 실패: {err}")
            failures.append(market)

    print("[daily_scan] 결과 업데이트(WIN/LOSS/EXPIRED 자동 판정) 실행...")
    updated, err = update_results()
    if err:
        print(f"[daily_scan] 결과 업데이트 오류: {err}")
        failures.append("update_results")
    else:
        print(f"[daily_scan] {updated}건 업데이트 완료")

    # 모의 추적(V4: 저변동·고점근접·추세) — 기존 스캔 결과와 별도 시트(paper_lowvol)에 기록
    print("[paper] 모의 추적 후보 스캔 시작...")
    try:
        paper_df = scan_lowvol_trend(date, MARKETS)
        if paper_df.empty:
            print("[paper] 후보 없음")
        else:
            print(
                f"[paper] 후보 {len(paper_df)}건 (유니버스 {int(paper_df['universe_n'].iloc[0])}종목, "
                f"ATR% 컷 {float(paper_df['atr_cut'].iloc[0])})"
            )
            ok, err, saved, skipped = save_paper_signals(paper_df, date)
            if ok:
                print(f"[paper] {saved}건 저장, {skipped}건 중복 스킵")
                paper_saved = saved
                already_done = saved == 0 and skipped > 0
            else:
                print(f"[paper] 저장 실패: {err}")
                failures.append("paper_save")
        judged, err = update_paper_results()
        if err:
            print(f"[paper] 판정 오류: {err}")
            failures.append("paper_update")
        else:
            print(f"[paper] {judged}건 판정 완료")
            paper_judged = judged
    except Exception as e:
        print(f"[paper] 모의 추적 실패: {e}")
        failures.append("paper")

    # 텔레그램 요약(비공개 채널이라 종목명 포함 가능). 하루 여러 번 도는 배치라 그날 첫 실행만 보내고, 실패는 항상 보냄
    if not already_done or failures:
        lines = [
            f"[매일 배치] 기준일 {date[:4]}-{date[4:6]}-{date[6:]}",
            "상태: " + ("정상" if not failures else f"일부 실패 ({', '.join(failures)})"),
            f"모의추적: 신규 후보 {paper_saved}건 기록, 판정 갱신 {paper_judged}건",
            f"눌림목 기록 판정 갱신 {updated}건",
            "",
            "참고 · 눌림목 후보 (검증되지 않은 조건, 판단 근거로 쓰지 마세요):",
            *(pullback_lines or ["- 오늘은 후보 없음"]),
        ]
        print(f"[notify] 텔레그램 요약 {'전송' if send_telegram(chr(10).join(lines)) else '건너뜀/실패'}")

    # 실패를 Actions에서 "성공"으로 보이지 않게 비정상 종료
    if failures:
        print(f"[daily_scan] 실패 항목: {', '.join(failures)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
