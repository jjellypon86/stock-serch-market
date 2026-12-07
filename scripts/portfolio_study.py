"""
10종목 포트폴리오 검증 리포트 — 무작위 10종목 1,000개 대비 선택 규칙의 우위를 측정해 마크다운으로 저장한다.
GitHub Actions(portfolio_study.yml)가 실행하고 결과를 Issue로 게시한다. 시트 접근 불필요(시세·종목목록만 사용).

사용: python scripts/portfolio_study.py <출력 파일 경로> [개월수=60] [종목수=300]
"""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backtest import PORTFOLIO_N, PORTFOLIO_PASS_PERCENTILE, run_portfolio_study


def _md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    for _, row in df.iterrows():
        lines.append("| " + " | ".join(str(row[c]) for c in cols) + " |")
    return "\n".join(lines)


def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("portfolio_report.md")
    months = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    sample = int(sys.argv[3]) if len(sys.argv) > 3 else 300

    result = run_portfolio_study(months, ["KOSPI", "KOSDAQ"], sample, 0)
    if not result or result["result"].empty:
        print("[portfolio_study] 결과가 없습니다. 데이터 확인 필요.")
        sys.exit(1)

    report = [
        f"@jjellypon86 {PORTFOLIO_N}종목 포트폴리오 검증 결과 ({months}개월, {sample}종목 샘플, KOSPI+KOSDAQ)",
        "",
        "## 방법",
        f"- 규칙: 거래 가능 종목 중 추세 종목(종가>MA60, MA60 상승)에서 `20일 고점 근접 순위 + 저변동 순위`가 가장 높은 {PORTFOLIO_N}종목 동일 비중",
        "- 보유 기간마다 전량 교체(왕복 비용 0.33%를 매번 차감, 보수적), 시장 = 같은 날 거래 가능 종목 평균",
        "- 대조군: 같은 날 같은 유니버스에서 무작위 10종목 포트폴리오 1,000개. 규칙이 그 분포의 상위 몇 %인지가 '무작위가 아닌 선택이 낫다'의 증거",
        f"- 합격 기준(사전 고정, 검정 3개 보정): 비용후 평균 초과 > 0, 무작위 대비 백분위 ≥ {PORTFOLIO_PASS_PERCENTILE:.0f}, t ≥ 2, 시작일 4가지 모두 평균 초과 > 0",
        "- 파이프라인 점검: '무작위 평균 초과'가 비용 수준(약 -0.33%)이면 정상입니다.",
        "",
        "## 표본",
        _md_table(result["meta"]),
        "",
        "## 결과 (시작일 1 기준)",
        _md_table(result["result"]),
        "",
        "## 시작일 4가지 로버스트니스",
        _md_table(result["robust"]),
        "",
        "---",
        "수급 필터 제외, 생존 편향 가능성, 전량 교체 가정(보수적). 실제 매매 권유가 아니라 증거의 강도를 보는 연구용 결과입니다.",
    ]
    out_path.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"[portfolio_study] 리포트 작성 완료: {out_path}")


if __name__ == "__main__":
    main()
