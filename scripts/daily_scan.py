"""
GitHub Actions에서 평일 장마감 후 실행하는 무인 스캔 스크립트.
scanner.py/sheets.py는 Streamlit 앱 전용이 아니라 순수 함수 위주라 그대로 재사용한다.
st.* 호출(progress/warning)은 ScriptRunContext 없이 실행돼도 경고만 찍고 무시되므로
Streamlit 서버 없이 `python scripts/daily_scan.py`로 직접 실행 가능.

필요한 환경: .streamlit/secrets.toml (워크플로에서 STREAMLIT_SECRETS_TOML 시크릿으로 생성)
"""

import os
import sys
from html import escape
from pathlib import Path

import FinanceDataReader as fdr
import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notify import send_telegram
from paper import save_paper_signals, scan_lowvol_trend, update_paper_results
from scanner import scan_day_trading
from sheets import is_configured, load_history, save_scan_results, update_results
from utils import get_last_trading_date, get_market_direction, get_stock_news

MARKETS = ["KOSPI", "KOSDAQ"]
DRY_DAYS_LIMIT = 3  # 후보가 이 거래일 수 이상 연속으로 없으면 기준 재점검 알림

with open("config.yaml") as _f:
    _cfg = yaml.safe_load(_f)


def _candidate_lines(r: pd.Series, market: str) -> list[str]:
    """눌림목 후보 1종목 (HTML 서식 — 외부 문자열은 이스케이프)"""
    buy, tp, sl = int(r["buy_price"]), int(r["take_profit"]), int(r["stop_loss"])
    lines = [
        "",
        f"<b>{escape(str(r['name']))}</b> ({r['ticker']}, {market})",
        f"진입 {buy:,} / 목표 {tp:,} ({(tp / buy - 1) * 100:+.1f}%) / 손절 {sl:,} ({(sl / buy - 1) * 100:+.1f}%)",
        f"손익비 {r['risk_reward']} · 눌림 {r['pullback_pct']}% · 최근 순매수일 기관 {r['inst_days']} 외국인 {r['foreign_days']}",
    ]
    for n in get_stock_news(str(r["ticker"]), 3):
        title = n["title"].replace("\\[", "[").replace("\\]", "]")  # 앱(마크다운)용 이스케이프 해제
        lines.append(f'• <a href="{escape(n["url"])}">{escape(title)}</a>')
    return lines


def _market_line(date: str) -> str:
    try:
        m = get_market_direction(date)
    except Exception:
        return "시장: 확인 실패"
    if m["trend"] == "unknown":
        return "시장: 확인 실패"
    warn = " ⚠️ 지수가 20일선 아래 — 신규 진입 주의" if m["trend"] == "하락" else ""
    return f"시장: KOSPI {m['kospi']:,} (20일선 대비 {m['gap_pct']:+.1f}%){warn}"


def _dry_days(date: str) -> int | None:
    """마지막으로 눌림목 후보가 기록된 뒤 지난 거래일 수 (확인 실패 시 None)"""
    try:
        df = load_history()
        scans = [str(d) for d in df.loc[df["strategy"] == "day", "scan_date"] if str(d) <= date]
        if not scans:
            return None
        last = max(scans)
        index = fdr.DataReader("KS11", f"{last[:4]}-{last[4:6]}-{last[6:]}", f"{date[:4]}-{date[4:6]}-{date[6:]}").index
        return int(sum(1 for d in index.strftime("%Y%m%d") if d > last))
    except Exception:
        return None


def _no_candidate_lines(date: str, funnels: dict[str, dict[str, int]]) -> list[str]:
    """후보가 없는 날의 안내. 연속 DRY_DAYS_LIMIT거래일 이상이면 어느 조건에서 많이 걸렸는지 함께 보냄"""
    lines = ["", "오늘은 조건을 통과한 종목이 없습니다."]
    days = _dry_days(date)
    if days is None:
        return lines + ["(연속 일수는 확인하지 못했습니다.)"]
    lines.append(f"후보 없음 {days}거래일째")
    if days < DRY_DAYS_LIMIT:
        return lines
    lines += ["", "🔧 <b>눌림목 기준 재점검이 필요합니다</b>", "오늘 많이 걸러진 조건:"]
    for market, funnel in funnels.items():
        top = sorted(funnel.items(), key=lambda kv: kv[1], reverse=True)[:4]
        lines.append(f"• {market}: " + escape(", ".join(f"{k} {v}종목" for k, v in top)))
    lines.append("Claude Code에서 '눌림목 기준 재점검'이라고 말씀해 주세요. 기준은 자동으로 바꾸지 않습니다.")
    return lines


def _performance_lines() -> list[str]:
    """눌림목 단기 기록의 실제 판정 성적 (현재 전략 버전과 전체)"""
    load_history.clear()
    df = load_history()
    if df.empty or "result" not in df.columns:
        return ["• 성적을 불러오지 못했습니다."]
    done = df[(df["strategy"] == "day") & df["result"].isin(["WIN", "LOSS", "EXPIRED"])]
    version = str(_cfg["strategy"]["version"])
    lines = []
    for label, part in ((f"현재 조건({version})", done[done["strategy_ver"] == version]), ("전체 기간", done)):
        if part.empty:
            lines.append(f"• {label}: 판정된 거래 없음")
            continue
        wins = int((part["result"] == "WIN").sum())
        mean = pd.to_numeric(part["profit_pct"], errors="coerce").mean()
        lines.append(f"• {label}: {len(part)}건 중 익절 {wins}건 ({wins / len(part) * 100:.0f}%), 평균 {mean:+.2f}%")
    return lines


def main() -> None:
    if not is_configured():
        print("[daily_scan] gcp_service_account 시크릿이 설정되지 않았습니다. 중단.")
        sys.exit(1)

    date = get_last_trading_date()
    print(f"[daily_scan] 기준일: {date}")

    failures: list[str] = []
    pullback_lines: list[str] = []  # 텔레그램(비공개)에만 쓰는 눌림목 후보 상세
    paper_saved = 0
    paper_judged = 0
    already_done = False  # 오늘 이미 앞선 실행이 기록했는지 — 텔레그램 요약 중복 방지
    funnels: dict[str, dict[str, int]] = {}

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
            funnels[market] = df.attrs.get("funnel", {})
            continue

        for _, r in df.iterrows():
            pullback_lines += _candidate_lines(r, market)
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

    # 텔레그램(비공개 채널이라 종목명 포함 가능). 하루 여러 번 도는 배치라 그날 첫 실행만 보내고, 실패는 항상 보냄
    manual = os.environ.get("GITHUB_EVENT_NAME") in ("workflow_dispatch", "push")  # 수동 실행은 사용자가 받으려고 돌린 것이라 항상 전송
    if not already_done or failures or manual:
        performance = _performance_lines()  # 시트 캐시를 비우고 최신 기록을 읽음
        lines = [
            f"<b>[눌림목] {date[:4]}-{date[4:6]}-{date[6:]}</b>",
            _market_line(date),
            *(pullback_lines or _no_candidate_lines(date, funnels)),
            "",
            "<b>규칙</b>: 다음날 시초가가 진입가 ±1% 이내일 때만 · 손절가에 닿으면 매도 · 5거래일 지나면 청산",
            "",
            "<b>실제 성적</b> (자동 판정)",
            *performance,
            "",
            "배치 상태: " + ("정상" if not failures else f"일부 실패 ({', '.join(failures)})")
            + f" · 눌림목 판정 {updated}건 · 모의추적 신규 {paper_saved}건, 판정 {paper_judged}건",
        ]
        sent = send_telegram(chr(10).join(lines), as_html=True)
        print(f"[notify] 텔레그램 요약 {'전송' if sent else '건너뜀/실패'}")

    # 실패를 Actions에서 "성공"으로 보이지 않게 비정상 종료
    if failures:
        print(f"[daily_scan] 실패 항목: {', '.join(failures)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
