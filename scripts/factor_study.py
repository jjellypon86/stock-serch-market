"""
팩터 검증 리포트 — 시세·거래량 기반 팩터 10개가 한국 시장에서 오래 작동했는지 측정해 마크다운으로 저장한다.
GitHub Actions(factor_study.yml)가 실행하고 결과를 Issue로 게시한다. 시트 접근 불필요.

사용: python scripts/factor_study.py <출력 파일 경로> [개월수=120] [종목수=300]
"""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backtest import FACTOR_T_PASS, FACTOR_YEAR_CONSISTENCY, run_factor_study


def _md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    for _, row in df.iterrows():
        lines.append("| " + " | ".join(str(row[c]) for c in cols) + " |")
    return "\n".join(lines)


def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("factor_report.md")
    months = int(sys.argv[2]) if len(sys.argv) > 2 else 120
    sample = int(sys.argv[3]) if len(sys.argv) > 3 else 300

    result = run_factor_study(months, ["KOSPI", "KOSDAQ"], sample)
    if not result or result["result"].empty:
        print("[factor_study] 결과가 없습니다. 데이터 확인 필요.")
        sys.exit(1)

    report = [
        f"@jjellypon86 팩터 검증 결과 ({months}개월, {sample}종목 샘플, KOSPI+KOSDAQ, 거래 가능 종목)",
        "",
        "## 방법",
        "- 팩터 10개(사전 고정): 모멘텀 12-1·6-1·3-1개월, 단기반전 1개월·1주, 저변동성, 52주 고점 근접, 20일 고점 근접, 소형·저유동성, 저최대일수익. 값이 클수록 이후 수익이 높을 것으로 기대하는 방향으로 부호를 맞춤",
        "- 20·60거래일마다 겹치지 않게 리밸런싱, 다음날 시가 매수 → N거래일째 종가. 평가는 순위상관(IC), 상위 20%−하위 20% 수익 차이, 상위 20% 롱온리 비용(0.33%) 후 시장 평균 대비 초과수익",
        f"- 합격(사전 고정, 검정 20개 보정): |IC t| ≥ {FACTOR_T_PASS:.0f}, 전반·후반 부호 일치, {FACTOR_YEAR_CONSISTENCY:.0f}% 이상의 해에서 같은 방향. '롱온리 가능'은 상위 20% 비용후 초과 > 0 이고 t ≥ 2",
        "- IC가 양수면 '기대한 방향대로' 작동, 음수면 반대로 작동했다는 뜻입니다.",
        "",
        "## 표본",
        _md_table(result["meta"]),
        "",
        "## 결과",
        _md_table(result["result"]),
        "",
        "---",
        "한계: 가치(PER/PBR)·퀄리티는 과거 시점 재무 데이터가 없어 제외했습니다. 현재 상장 종목만 쓴 생존 편향이 기간이 길수록 커집니다(상장폐지 종목 부재). 수급·공시 정보는 제외. 실제 매매 권유가 아니라 증거의 강도를 보는 연구용 결과입니다.",
    ]
    out_path.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"[factor_study] 리포트 작성 완료: {out_path}")


if __name__ == "__main__":
    main()
