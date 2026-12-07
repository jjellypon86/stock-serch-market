"""
주간 아이디어 발굴 — 조건 통과 후보를 비공개 시트(ideas_growth)에 기록하고, 20/60거래일이 지난 이전 후보의 성적을 판정한다.
GitHub Actions(weekly_ideas.yml)가 매주 실행한다. 공개 로그·Issue에는 종목명을 남기지 않고 개수와 집계만 출력한다.

필요한 환경: .streamlit/secrets.toml (워크플로에서 STREAMLIT_SECRETS_TOML 시크릿으로 생성)
사용: python scripts/weekly_ideas.py <요약 파일 경로>
"""

import sys
from html import escape
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ideas import (
    P,
    apply_idea_filter,
    build_idea_pool,
    checklist_for_row,
    enrich_candidates,
    fetch_company_card,
    load_ideas_history,
    save_ideas,
    summarize_by_checklist,
    summarize_ideas,
    update_ideas_results,
)
from notify import send_telegram
from paper import load_paper_history, summarize_paper
from sheets import is_configured
from utils import get_last_trading_date, get_stock_news


def _f(value: object, spec: str) -> str:
    """텔레그램 표시용 숫자 포맷 (결측은 –)"""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "–"
    return "–" if number != number else format(number, spec)


def _candidate_message(no: int, total: int, r: pd.Series) -> str:
    """후보 1종목의 상세 카드(앱과 같은 정보). HTML 서식이므로 외부 문자열은 모두 이스케이프"""
    ticker = str(r["ticker"])
    check = checklist_for_row(r)
    card = fetch_company_card(ticker)
    lines = [
        f"<b>{no}/{total} {escape(str(r['name']))}</b> ({ticker}, {r['market']}) · 충족 {check['met']}/{check['total']}",
        "",
    ]
    for item in check["items"]:
        mark = "✅" if item["충족"] is True else ("❌" if item["충족"] is False else "➖")
        value = item["값"] or ("금융업은 적용 안 함" if r.get("financial") and item["항목"] == "재무 건전성" else "정보 없음")
        lines.append(f"{mark} {item['항목']}: {escape(str(value))}")
    lines += [
        "",
        f"종가 {_f(r['close'], ',.0f')}원 · 시총 {_f(r['mcap_eok'], ',.0f')}억",
        f"ROE {_f(r.get('roe'), '.1f')}% · PER {_f(r.get('per'), '.1f')} · PBR {_f(r.get('pbr'), '.2f')} · "
        f"배당 {escape(card['dividend'] or '–')}",
        f"최근 확정 분기 {r['quarter']}",
    ]
    if card["summary"]:
        lines += ["", escape(card["summary"])]
    news = get_stock_news(ticker, 3)
    if news:
        lines += ["", "<b>최근 뉴스</b>"]
        for n in news:
            title = n["title"].replace("\\[", "[").replace("\\]", "]")  # 앱(마크다운)용 이스케이프 해제
            lines.append(f'• <a href="{escape(n["url"])}">{escape(title)}</a> ({n["date"][:10]})')
    return "\n".join(lines)


def _stat_lines(rows: list[dict[str, object]]) -> list[str]:
    return ["• " + escape(", ".join(f"{k} {v}" for k, v in row.items())) for row in rows] or ["• 아직 판정 전"]


def _send_report(date: str, picked: pd.DataFrame) -> None:
    """텔레그램(비공개)으로 앱의 아이디어 탭 내용을 모두 전송 — 공개 Issue에는 종목명 없이 집계만 남긴다"""
    total = len(picked)
    header = [
        f"<b>[주간 아이디어] {date[:4]}-{date[4:6]}-{date[6:]} · 후보 {total}개</b>",
        "추천이 아니라 조건 통과 목록입니다. 수익성은 아직 검증되지 않았습니다.",
        "",
        "<b>한눈에 보기</b> (매출 증가율 순, 평가 순위 아님)",
    ]
    for no, (_, r) in enumerate(picked.iterrows(), start=1):
        check = checklist_for_row(r)
        header.append(
            f"{no}. {escape(str(r['name']))} · 충족 {check['met']}/{check['total']} · 매출 {_f(r['rev_yoy'], '+.0f')}%"
        )
    sent = int(send_telegram("\n".join(header), as_html=True))

    for no, (_, r) in enumerate(picked.iterrows(), start=1):
        sent += int(send_telegram(_candidate_message(no, total, r), as_html=True, silent=True))

    history = load_ideas_history()
    paper = summarize_paper(load_paper_history())
    footer = [
        "<b>지금까지의 성적</b> (시장지수 대비, 비용 0.33% 반영)",
        *_stat_lines(summarize_ideas(history)),
        "",
        "<b>체크 충족 수별 성적</b> (30건 미만은 표본 부족)",
        *_stat_lines(summarize_by_checklist(history)),
        "",
        "<b>모의추적(저변동·고점근접·추세)</b>",
        *_stat_lines([paper] if paper else []),
        "",
        "<b>조건</b>: 매출 전년동기 +20%↑, 52주 고점 대비 -20~-50%, 영업이익 흑자, 고변동·급등·우선주 제외, 금융주는 최대 5개(부채비율 미적용)",
        "<b>체크 기준</b>: 매출 +30%↑ · 4분기 연속 흑자 · 부채비율 200%↓ · 영업이익률 5%↑ · 고점 대비 -20~-35% · 변동성 45%↓",
    ]
    sent += int(send_telegram("\n".join(footer), as_html=True, silent=True))
    print(f"[notify] 텔레그램 {sent}/{total + 2}건 전송")


def main() -> None:
    if not is_configured():
        print("[ideas] gcp_service_account 시크릿이 설정되지 않았습니다. 중단.")
        sys.exit(1)
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("ideas_summary.md")

    date = get_last_trading_date()
    print(f"[ideas] 기준일: {date}")
    pool = build_idea_pool(date)
    if pool.empty:
        print("[ideas] 후보 풀이 비었습니다(시세·재무 조회 실패 가능).")
        sys.exit(1)
    picked = enrich_candidates(apply_idea_filter(pool))
    print(f"[ideas] 풀 {len(pool)}종목(재무 확인 가능) → 조건 통과 {len(picked)}종목")
    met5 = sum(1 for _, r in picked.iterrows() if int(checklist_for_row(r)["met"]) >= 5)
    print(f"[ideas] 체크리스트 5개 이상 충족 {met5}종목")
    print(f"[ideas] 풀의 매출증가율 중앙값 {pool['rev_yoy'].median():.1f}%, 20% 이상 {(pool['rev_yoy'] >= 20).sum()}종목")

    ok, err, saved, skipped, backfilled = save_ideas(picked, date) if not picked.empty else (True, "", 0, 0, 0)
    if not ok:
        print(f"[ideas] 저장 실패: {err}")
        sys.exit(1)
    print(f"[ideas] {saved}건 저장, {skipped}건 중복 스킵(그중 {backfilled}건 새 지표 보강)")

    judged, err = update_ideas_results()
    if err:
        print(f"[ideas] 판정 오류: {err}")
        sys.exit(1)
    print(f"[ideas] 과거 후보 {judged}건 판정 갱신")

    load_ideas_history.clear()
    stats = summarize_ideas(load_ideas_history())

    lines = [
        f"@jjellypon86 주간 아이디어 발굴 ({date} 종가 기준)",
        "",
        f"- 거래 가능 종목 중 재무 확인이 된 {len(pool)}종목에서 **조건을 통과한 후보 {len(picked)}개**를 비공개 시트에 기록했습니다.",
        "- **목록은 앱의 '💡 아이디어' 탭에서 확인하세요.** 종목명은 공개 저장소 보호를 위해 이 알림에 쓰지 않습니다.",
        f"- 조건: 최근 확정 분기 매출 전년동기 대비 +{float(P['min_rev_yoy']):.0f}% 이상, 52주 고점 대비 {float(P['fall_min']):.0f}%~{float(P['fall_max']):.0f}%, "
        f"최근 분기 영업이익 흑자, 변동성 상위 {P['vol_cut_pct']}%·최근 급등 종목·우선주 제외(금융주는 별도 한도). 추천이 아니라 조건 통과 목록입니다.",
        f"- 기준 체크리스트(성장·이익·재무 건전성·수익성·주가 위치·변동성)를 5개 이상 충족한 후보: {met5}개 (앱 후보 표·상세 카드에서 확인)",
        "",
        "## 지금까지의 성적 (20·60거래일 뒤 시장지수 대비, 비용 0.33% 반영)",
    ]
    if stats:
        for s in stats:
            lines.append("- " + ", ".join(f"{k} {v}" for k, v in s.items()))
    else:
        lines.append("- 아직 판정된 후보가 없습니다. 첫 판정은 첫 기록일의 20거래일 뒤부터입니다.")
    lines += [
        "",
        "이 조건 조합이 수익을 낸다는 증거는 아직 없습니다. 성적이 쌓여 t값이 계산되면(약 5개월 후) 그때 판단 재료가 됩니다.",
    ]
    if bool(P.get("telegram", False)):
        _send_report(date, picked)

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[ideas] 요약 작성 완료: {out_path}")


if __name__ == "__main__":
    main()
