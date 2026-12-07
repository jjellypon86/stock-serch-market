"""
주간 아이디어 발굴 — 조건 통과 후보를 비공개 시트(ideas_growth)에 기록하고, 20/60거래일이 지난 이전 후보의 성적을 판정한다.
GitHub Actions(weekly_ideas.yml)가 매주 실행한다. 공개 로그·Issue에는 종목명을 남기지 않고 개수와 집계만 출력한다.

필요한 환경: .streamlit/secrets.toml (워크플로에서 STREAMLIT_SECRETS_TOML 시크릿으로 생성)
사용: python scripts/weekly_ideas.py <요약 파일 경로>
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ideas import (
    P,
    apply_idea_filter,
    build_idea_pool,
    checklist_for_row,
    enrich_candidates,
    load_ideas_history,
    save_ideas,
    summarize_ideas,
    update_ideas_results,
)
from notify import send_telegram
from sheets import is_configured
from utils import get_last_trading_date


def _f(value: object, spec: str) -> str:
    """텔레그램 표시용 숫자 포맷 (결측은 –)"""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "–"
    return "–" if number != number else format(number, spec)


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
        f"최근 분기 영업이익 흑자, 변동성 상위 {P['vol_cut_pct']}%·최근 급등 종목 제외. 추천이 아니라 조건 통과 목록입니다.",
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
    # 텔레그램(비공개)에는 후보 전체 목록을 보냄 — 공개 Issue에는 종목명 없이 집계만 남김
    msg = [
        f"[주간 아이디어] 기준일 {date[:4]}-{date[4:6]}-{date[6:]} · 후보 {len(picked)}개",
        "추천이 아닙니다. 기준 체크는 참고용이고 수익성은 미검증입니다. 상세(회사 소개·뉴스)는 앱 '💡 아이디어' 탭에서 확인하세요.",
        "",
    ]
    for _, r in picked.iterrows():
        c = checklist_for_row(r)
        msg.append(
            f"• {r['name']}({r['ticker']}) 충족 {c['met']}/{c['total']} | 매출 {_f(r['rev_yoy'], '+.0f')}% | "
            f"영업이익률 {_f(r.get('op_margin'), '.1f')}% | 부채비율 {_f(r.get('debt_ratio'), '.0f')}% | "
            f"PER {_f(r.get('per'), '.1f')} PBR {_f(r.get('pbr'), '.2f')} | 52주 {_f(r['high52'], '.0f')}% | 변동성 {_f(r['vol60'], '.0f')}%"
        )
    msg += ["", "지금까지의 성적:"]
    msg += ["- " + ", ".join(f"{k} {v}" for k, v in st.items()) for st in stats] or ["- 아직 판정된 후보가 없습니다."]
    print(f"[notify] 텔레그램 주간 목록 {'전송' if send_telegram(chr(10).join(msg)) else '건너뜀/실패'}")

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[ideas] 요약 작성 완료: {out_path}")


if __name__ == "__main__":
    main()
