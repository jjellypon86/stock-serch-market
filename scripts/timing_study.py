"""
종목 고정 타이밍 검증 리포트 — "이미 고른 종목에서 눌림목 신호 때 사는 게 같은 종목을 아무 때나 사는 것보다 나은가"를
종목 선택 효과와 시장 방향을 제거하고 측정해 마크다운으로 저장한다.
GitHub Actions(timing_study.yml)가 실행하고 결과를 Issue로 게시한다. 시세·종목목록만 사용(개인 종목·시트 정보 없음).

사용: python scripts/timing_study.py <출력 파일 경로> [개월수=120] [종목수=300]
"""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backtest import TIMING_T_PASS, run_timing_study


def _md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    for _, row in df.iterrows():
        lines.append("| " + " | ".join(str(row[c]) for c in cols) + " |")
    return "\n".join(lines)


def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("timing_report.md")
    months = int(sys.argv[2]) if len(sys.argv) > 2 else 120
    sample = int(sys.argv[3]) if len(sys.argv) > 3 else 300

    result = run_timing_study(months, ["KOSPI", "KOSDAQ"], sample)
    if not result or result["result"].empty:
        print("[timing_study] 결과가 없습니다. 데이터 확인 필요.")
        sys.exit(1)

    report = [
        f"@jjellypon86 종목 고정 타이밍 검증 결과 ({months}개월, {sample}종목 샘플, KOSPI+KOSDAQ, 거래 가능 종목)",
        "",
        "## 질문",
        "이미 마음에 둔 종목이 있을 때, 눌림목 신호가 올 때 사는 게 **그 종목을 아무 때나 사는 것보다** 나은가?",
        "",
        "## 방법",
        "- 효과 = (신호일 매수 후 N거래일 수익의 시장 대비 초과) − (그 종목의 평균 초과수익). 종목 선택 효과와 같은 날 시장 방향을 제거한 **순수 타이밍 효과**입니다. 다음날 시가 매수 → N거래일째 종가.",
        "- 신호(눌림목): 3일 중 2일 이상 하락, 종가가 MA20 -2.1%~+1%, MA20 3일 연속 상승, RSI ≤ 70.",
        "  - 전체 종목: 추가로 종가 > MA60 이고 MA60 상승(추세 속 눌림).",
        "  - 빠진 종목: 52주 고점 대비 -20%~-60% 종목에서 같은 눌림(추세 조건 대신 낙폭 조건). '차트가 빠진' 종목에 대응하는 시세 기반 근사입니다.",
        f"- 합격(사전 고정, 검정 6개): 신호 구간 블록 t와 종목 단위 t가 모두 |t| ≥ {TIMING_T_PASS}, 전반·후반 부호 일치. 효과가 양(+)이면 눌림목에서 사는 편이 낫다는 뜻.",
        "",
        "## 표본",
        _md_table(result["meta"]),
        "",
        "## 결과",
        _md_table(result["result"]),
        "",
        "---",
        "한계: 재무(매출 증가)는 포함하지 않았습니다. '매출 증가 + 차트 하락'의 매출 부분은 이 검증으로 판단할 수 없습니다. 현재 상장 종목만 쓴 생존 편향이 있습니다. 투자 자문이 아닌 연구용 결과입니다.",
    ]
    out_path.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"[timing_study] 리포트 작성 완료: {out_path}")


if __name__ == "__main__":
    main()
