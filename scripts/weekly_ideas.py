"""
주간 아이디어 발굴 — 조건 통과 후보를 비공개 시트(ideas_growth)에 기록하고, 20/60거래일이 지난 이전 후보의 성적을 판정한다.
GitHub Actions(weekly_ideas.yml)가 매주 실행한다. 공개 로그·Issue에는 종목명을 남기지 않고 개수와 집계만 출력한다.

필요한 환경: .streamlit/secrets.toml (워크플로에서 STREAMLIT_SECRETS_TOML 시크릿으로 생성)
사용: python scripts/weekly_ideas.py <요약 파일 경로>
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ideas import apply_idea_filter, build_idea_pool, load_ideas_history, save_ideas, summarize_ideas, update_ideas_results
from sheets import is_configured
from utils import get_last_trading_date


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
    picked = apply_idea_filter(pool)
    print(f"[ideas] 풀 {len(pool)}종목(재무 확인 가능) → 조건 통과 {len(picked)}종목")
    print(f"[ideas] 풀의 매출증가율 중앙값 {pool['rev_yoy'].median():.1f}%, 20% 이상 {(pool['rev_yoy'] >= 20).sum()}종목")

    ok, err, saved, skipped = save_ideas(picked, date) if not picked.empty else (True, "", 0, 0)
    if not ok:
        print(f"[ideas] 저장 실패: {err}")
        sys.exit(1)
    print(f"[ideas] {saved}건 저장, {skipped}건 중복 스킵")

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
        "- 조건: 최근 확정 분기 매출 전년동기 대비 +20% 이상, 52주 고점 대비 -20%~-50%, 최근 분기 영업이익 흑자, 변동성 상위 30%·최근 급등 종목 제외. 추천이 아니라 조건 통과 목록입니다.",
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
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[ideas] 요약 작성 완료: {out_path}")


if __name__ == "__main__":
    main()
