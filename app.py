from datetime import datetime

import pandas as pd
import streamlit as st

from backtest import run_backtest, run_backtest_grid, run_edge_study, run_variant_study
from paper import load_paper_history, summarize_paper, update_paper_results
from ideas import checklist_for_row, fetch_company_card, load_ideas_history, summarize_by_checklist, summarize_ideas
from scanner import scan_day_trading, scan_swing
from analysis import calc_feature_distribution, run_full_analysis
from sheets import evaluate_strategy, is_configured, load_history, save_analysis_report, save_scan_results, update_results
from utils import get_last_trading_date, get_market_direction, get_stock_news

_COIN_SCANNER_ERR: str = ""
try:
    from coin_scanner import (
        scan_coin_day,
        scan_coin_day_debug,
        scan_coin_swing,
        scan_coin_swing_debug,
    )
    _COIN_SCANNER_OK = True
except Exception as _e:
    _COIN_SCANNER_OK = False
    _COIN_SCANNER_ERR = str(_e)

from coin_sheets import (
    evaluate_coin_strategy,
    is_coin_configured,
    load_coin_history,
    save_coin_scan_results,
    update_coin_results,
)
from coin_utils import get_btc_direction

st.set_page_config(
    page_title="K-Quant Tracker",
    page_icon="📈",
    layout="centered",
)

st.title("📈 K-Quant Tracker")
st.caption("한국 주식 눌림목 + 수급 기반 종목 스캐너")

with st.sidebar:
    st.header("스캔 설정")
    market = st.selectbox("시장 선택", ["KOSPI", "KOSDAQ"], index=0)
    default_date = get_last_trading_date()
    scan_date = st.date_input("조회 날짜", value=datetime.strptime(default_date, "%Y%m%d").date())
    date_str = scan_date.strftime("%Y%m%d") if scan_date else default_date
    st.caption(f"조회 기준일: {date_str[:4]}.{date_str[4:6]}.{date_str[6:]}")

if "df_day" not in st.session_state:
    st.session_state.df_day = pd.DataFrame()
if "df_swing" not in st.session_state:
    st.session_state.df_swing = pd.DataFrame()
if "df_coin_day" not in st.session_state:
    st.session_state.df_coin_day = pd.DataFrame()
if "df_coin_swing" not in st.session_state:
    st.session_state.df_coin_swing = pd.DataFrame()
if "last_scan_coin_day_time" not in st.session_state:
    st.session_state.last_scan_coin_day_time = None
if "last_scan_coin_swing_time" not in st.session_state:
    st.session_state.last_scan_coin_swing_time = None
if "debug_coin_day" not in st.session_state:
    st.session_state.debug_coin_day: dict[str, int] = {}
if "debug_coin_swing" not in st.session_state:
    st.session_state.debug_coin_swing: dict[str, int] = {}

tab_day, tab_swing, tab_backtest, tab_verify, tab_coin_day, tab_coin_swing, tab_coin_verify, tab_paper, tab_ideas = st.tabs([
    "📊 단기 (당일 매매)", "📅 스윙 (1주일)", "🔬 백테스트", "📈 검증",
    "🪙 코인 단기", "🪙 코인 스윙", "🪙 코인 검증", "📡 모의추적", "💡 아이디어",
])


def render_stock_card(row: pd.Series) -> None:
    """종목 카드: 매수가 / 현재가 / 익절가 / 손절가 / 수급 / 뉴스"""
    expander_label = (
        f"**{row['name']}** ({row['ticker']})"
        f"  —  눌림 {row['pullback_pct']:+.1f}%"
        f"  /  손익비 {row['risk_reward']}:1"
    )
    with st.expander(expander_label):
        # 가격 2×2 배치 (숫자가 길어도 잘리지 않도록)
        r1c1, r1c2 = st.columns(2)
        r1c1.metric(
            "매수 참고가 💰",
            f"{row['buy_price']:,}원",
            delta="스캔 즉시 시장가 진입",
            delta_color="off",
        )
        r1c2.metric("현재가", f"{int(row['close']):,}원")

        r2c1, r2c2 = st.columns(2)
        r2c1.metric(
            "익절가 🎯",
            f"{row['take_profit']:,}원",
            delta=f"+{round((row['take_profit'] / row['close'] - 1) * 100, 1)}%",
        )
        r2c2.metric(
            "손절가 🛑",
            f"{row['stop_loss']:,}원",
            delta=f"{round((row['stop_loss'] / row['close'] - 1) * 100, 1)}%",
            delta_color="inverse",
        )

        st.divider()

        # 수급 정보
        inst_days = row.get("inst_days", 0)
        foreign_days = row.get("foreign_days", 0)
        if inst_days == 0 and foreign_days == 0:
            st.caption("수급 데이터 미확인")
        else:
            col_i, col_f = st.columns(2)
            col_i.info(f"🏦 기관 3일중 **{inst_days}일** 순매수")
            col_f.info(f"🌍 외국인 3일중 **{foreign_days}일** 순매수")

        st.caption(
            f"거래량 비율: {row.get('vol_ratio', 0):.2f}배  |  "
            f"눌림폭: {row['pullback_pct']:+.2f}%"
        )

        st.divider()

        # 관련 뉴스
        news_list = get_stock_news(row["ticker"])
        if news_list:
            st.markdown("**📰 관련 뉴스**")
            for news in news_list:
                st.markdown(f"- [{news['title']}]({news['url']}) `{news['date']}`")
        else:
            st.caption("뉴스 데이터 없음")


def render_btc_banner() -> None:
    """BTC 시장 방향 배너"""
    direction = get_btc_direction()
    if direction == "상승":
        st.success("🟢 BTC 상승 추세 — 스캔 정상 실행")
    elif direction == "하락":
        st.error("🔴 BTC 하락 추세 — 스캔 중단 (BTC MA60 이하), 신호 신뢰도 낮음")
    else:
        st.warning("🟡 BTC 중립 — BTC MA20~MA60 사이, 선택적 진입")


def render_coin_scan_time(last_time: datetime | None) -> None:
    """마지막 스캔 시간과 오늘 스캔 완료 여부 표시"""
    if last_time is None:
        st.caption("⚠️ 아직 스캔 전 — 매일 오전 9시 이후 스캔 권장")
        return
    time_str = last_time.strftime("%Y-%m-%d %H:%M")
    if last_time.date() == datetime.now().date():
        st.caption(f"✅ 오늘 스캔 완료 — 마지막 스캔: {time_str}")
    else:
        st.caption(f"⚠️ 오늘 스캔 전 — 마지막 스캔: {time_str}")


def render_coin_filter_debug(debug: dict[str, int]) -> None:
    """필터 진단 expander: 각 필터 통과 코인 수 표시"""
    with st.expander("🔍 필터 진단 — 어느 단계에서 코인이 탈락하는가"):
        if not debug:
            st.info("스캔을 실행하면 필터 진단 결과가 여기에 표시됩니다.")
            return
        if "BTC방향_차단" in debug:
            st.error("BTC 방향 조건 미충족으로 스캔이 실행되지 않았습니다.")
            return
        rows = [{"필터 단계": k, "통과 코인 수": v} for k, v in debug.items()]
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
        total = debug.get("0_입력", 0)
        final = debug.get("7_RSI", 0)
        if total > 0:
            st.caption(f"전체 {total}개 코인 중 최종 {final}개 통과 ({final/total*100:.1f}%)")


def render_coin_card(row: pd.Series) -> None:
    """코인 단건 상세 카드"""
    ticker = str(row["ticker"])
    close = float(row["close"])
    tp = float(row["take_profit"])
    sl = float(row["stop_loss"])
    rr = float(row["risk_reward"])
    pullback_pct = float(row["pullback_pct"])
    rsi = float(row.get("rsi", 0) or 0)

    label = (
        f"**{ticker}**"
        f"  —  눌림 {pullback_pct:+.1f}%"
        f"  /  손익비 {rr}:1"
        f"  /  RSI {rsi:.0f}"
    )
    with st.expander(label, expanded=True):
        r1c1, r1c2 = st.columns(2)
        r1c1.metric("매수 참고가 💰", f"{close:,.0f}원", delta="현재 종가 기준", delta_color="off")
        r1c2.metric("RSI", f"{rsi:.1f}", delta="75 이하 통과", delta_color="off")

        r2c1, r2c2 = st.columns(2)
        tp_pct = round((tp / close - 1) * 100, 1)
        sl_pct = round((sl / close - 1) * 100, 1)
        r2c1.metric("익절가 🎯", f"{tp:,.0f}원", delta=f"+{tp_pct}%")
        r2c2.metric("손절가 🛑", f"{sl:,.0f}원", delta=f"{sl_pct}%", delta_color="inverse")

        st.divider()
        col_a, col_b = st.columns(2)
        col_a.info(f"📊 눌림폭: **{pullback_pct:+.2f}%**")
        col_b.info(f"⚡ ATR: **{float(row.get('atr', 0) or 0):,.4f}**")

        with st.expander("📋 매매 가이드"):
            st.markdown(f"""
- **진입**: 스캔 확인 즉시 빗썸에서 **시장가 매수** (현재가 {close:,.0f}원 기준)
- **익절 목표**: {tp:,.0f}원 (현재가 대비 **+{tp_pct}%**)
- **손절 기준**: {sl:,.0f}원 (현재가 대비 **{sl_pct}%**)
- **손익비**: {rr}:1
- **보유 기간**: 단기 최대 5일 / 스윙 최대 10일
- ⚠️ 코인은 24/7 거래 — 신호 확인 후 바로 진입, 지체할수록 가격 변화 발생
""")


def render_metric_cards(df: pd.DataFrame) -> None:
    """베스트 3 요약 카드"""
    top3 = df.head(3)
    cols = st.columns(len(top3))
    for col, (_, row) in zip(cols, top3.iterrows()):
        with col:
            st.metric(
                label=row["name"],
                value=f"{int(row['close']):,}원",
                delta=f"눌림 {row['pullback_pct']:+.1f}%",
            )


# 단기 탭
with tab_day:
    st.subheader("단기 눌림목 종목")
    st.caption(
        "조건: 종가 > MA20 > MA60 & 최근 3일 중 하락 2일↑ & MA20 ±3% 이내 "
        "& 거래량 감소 & 기관/외국인 3일중 2일↑ 순매수"
    )
    with st.expander("📖 조건 해설 & 매수 가이드"):
        st.markdown("""
**조건 해설**

| 조건 | 의미 |
|------|------|
| 종가 > MA20 > MA60 | 단기·중기 모두 우상향 중인 종목. 추세가 살아있는 상태에서만 진입 |
| 최근 3일 중 하락 2일↑ | 상승 추세 중 단기 쉬어가는 구간(눌림) 확인. 조정이 너무 짧으면 아직 눌림 미완성 |
| MA20 ±3% 이내 | 20일선이 지지선 역할을 할 수 있는 가격대. 너무 멀면 반등 폭이 불확실 |
| 거래량 감소 | 눌림 중 매도세가 약해진 신호. 거래량 없이 빠지는 건 공포 매도가 아닌 자연스러운 조정 |
| 기관/외국인 순매수 2일↑ | 스마트머니가 이 가격대를 좋게 본다는 뜻. 개인 혼자 받치는 종목은 제외 |

---

**매수 가이드**

- **진입 타이밍**: 스캔 다음날 장 시작 후 **시초가 ±1% 이내**에서 매수. 갭 상승으로 이미 많이 올랐으면 진입 포기
- **목표 수익**: 익절가까지 +5% 내외 (ATR 기반으로 종목마다 다름)
- **손절 원칙**: 손절가 터치 즉시 매도. 기다리면 손실 커짐
- **만기 원칙**: 5거래일 내 익절/손절 없으면 **무조건 청산**. 미련 금지
- **분할 매수 금지**: 손절가 아래로 더 빠졌을 때 추가 매수는 전략 외 행동
""")


    if st.button("🔍 단기 스캔 시작", key="btn_day"):
        mkt = get_market_direction(date_str)
        if mkt["trend"] == "하락":
            st.warning(
                f"⚠️ KOSPI {mkt['kospi']:,} / MA20 {mkt['ma20']:,} ({mkt['gap_pct']:+.1f}%)"
                " — 지수 하락 구간. 개별 신호 신뢰도 낮을 수 있음"
            )
        with st.spinner("스캔 중..."):
            st.session_state.df_day = scan_day_trading(date_str, market)
        if st.session_state.df_day.empty:
            st.info("조건에 맞는 종목이 없습니다.")
        else:
            saved, err, n_saved, n_skip = save_scan_results(st.session_state.df_day, "day", market, date_str)
            parts = ([f"{n_saved}개 저장"] if n_saved else []) + ([f"{n_skip}개 중복 건너뜀"] if n_skip else [])
            detail = " / ".join(parts) if parts else "변경 없음"
            if saved:
                st.success(f"베스트 {len(st.session_state.df_day)}개 최종 추천 — {detail}")
            else:
                st.success(f"베스트 {len(st.session_state.df_day)}개 최종 추천")
                if err:
                    st.error(f"Sheets 저장 실패: {err}")

    df_day = st.session_state.df_day
    if not df_day.empty:
        render_metric_cards(df_day)

        st.divider()
        st.subheader("베스트 3 최종 추천 상세")
        st.caption("매수 참고가 기준: 스캔 당일 종가 / 다음날 시초가 ±1% 이내 진입 권장")

        for _, row in df_day.iterrows():
            render_stock_card(row)

        st.divider()
        st.subheader("선정 결과")
        df_day_display = df_day.rename(columns={
            "ticker": "종목코드", "name": "종목명",
            "buy_price": "매수참고가", "close": "현재가",
            "pullback_pct": "눌림(%)", "vol_ratio": "거래량비율",
            "inst_days": "기관순매수일", "foreign_days": "외국인순매수일",
            "take_profit": "익절가", "stop_loss": "손절가",
            "risk_reward": "손익비", "net_profit_pct": "예상수익률(%)",
        })
        st.dataframe(
            df_day_display.style.format({
                "매수참고가": "{:,}", "현재가": "{:,}",
                "익절가": "{:,}", "손절가": "{:,}",
            }),
            use_container_width=True,
            hide_index=True,
        )

# 스윙 탭
with tab_swing:
    st.subheader("스윙 눌림목 종목")
    st.caption(
        "조건: 종가 > MA60 > MA120 & 최근 5일 중 하락 3일↑ & MA60 ±3% 이내 "
        "& 거래량 감소 & 기관/외국인 3일중 2일↑ 순매수"
    )
    with st.expander("📖 조건 해설 & 매수 가이드"):
        st.markdown("""
**조건 해설**

| 조건 | 의미 |
|------|------|
| 종가 > MA60 > MA120 | 중기·장기 모두 우상향. 단기 전략보다 더 긴 추세가 살아있는 종목만 |
| 최근 5일 중 하락 3일↑ | 1주일 가량의 조정 구간 확인. 충분히 눌렸을 때 진입해야 반등 여력이 생김 |
| MA60 ±3% 이내 | 60일선 근처에서 지지를 받을 수 있는 가격대 |
| 거래량 감소 | 조정 중 매도세 소진. 거래량이 줄며 빠지는 건 건강한 눌림 |
| 기관/외국인 순매수 2일↑ | 중장기 투자자(기관/외국인)가 이 가격대를 매집 구간으로 보는 신호 |

---

**매수 가이드**

- **진입 타이밍**: 스캔 다음날 장 시작 후 **시초가 ±1% 이내**에서 매수. 단기보다 갭 변동이 크므로 주의
- **목표 수익**: 익절가까지 +7% 내외 (ATR 기반으로 종목마다 다름)
- **손절 원칙**: 손절가(-3%) 터치 즉시 매도. MA60을 완전히 이탈하면 추세 전환 가능성 높음
- **만기 원칙**: 10거래일(2주) 내 결판. 2주가 지나도 안 움직이는 종목은 추진력 없는 것
- **뉴스 확인**: 스윙은 보유 기간이 길어서 중간에 실적·공시 이슈가 터질 수 있음. 매수 후에도 뉴스 모니터링 권장
""")


    if st.button("🔍 스윙 스캔 시작", key="btn_swing"):
        mkt = get_market_direction(date_str)
        if mkt["trend"] == "하락":
            st.warning(
                f"⚠️ KOSPI {mkt['kospi']:,} / MA20 {mkt['ma20']:,} ({mkt['gap_pct']:+.1f}%)"
                " — 지수 하락 구간. 개별 신호 신뢰도 낮을 수 있음"
            )
        with st.spinner("스캔 중... (전 종목 분석으로 수 분 소요될 수 있습니다)"):
            st.session_state.df_swing = scan_swing(date_str, market)
        if st.session_state.df_swing.empty:
            st.info("조건에 맞는 종목이 없습니다.")
        else:
            saved, err, n_saved, n_skip = save_scan_results(st.session_state.df_swing, "swing", market, date_str)
            parts = ([f"{n_saved}개 저장"] if n_saved else []) + ([f"{n_skip}개 중복 건너뜀"] if n_skip else [])
            detail = " / ".join(parts) if parts else "변경 없음"
            if saved:
                st.success(f"베스트 {len(st.session_state.df_swing)}개 최종 추천 — {detail}")
            else:
                st.success(f"베스트 {len(st.session_state.df_swing)}개 최종 추천")
                if err:
                    st.error(f"Sheets 저장 실패: {err}")

    df_swing = st.session_state.df_swing
    if not df_swing.empty:
        render_metric_cards(df_swing)

        st.divider()
        st.subheader("베스트 3 최종 추천 상세")
        st.caption("매수 참고가 기준: 스캔 당일 종가 / 다음날 시초가 ±1% 이내 진입 권장")

        for _, row in df_swing.iterrows():
            render_stock_card(row)

        st.divider()
        st.subheader("선정 결과")
        df_swing_display = df_swing.rename(columns={
            "ticker": "종목코드", "name": "종목명",
            "buy_price": "매수참고가", "close": "현재가",
            "pullback_pct": "눌림(%)", "vol_ratio": "거래량비율",
            "inst_days": "기관순매수일", "foreign_days": "외국인순매수일",
            "ma60": "MA60", "ma120": "MA120",
            "take_profit": "익절가", "stop_loss": "손절가",
            "risk_reward": "손익비",
        })
        st.dataframe(
            df_swing_display.style.format({
                "매수참고가": "{:,}", "현재가": "{:,}",
                "MA60": "{:,}", "MA120": "{:,}",
                "익절가": "{:,}", "손절가": "{:,}",
            }),
            use_container_width=True,
            hide_index=True,
        )

# 백테스트 탭
with tab_backtest:
    st.subheader("전략 백테스트")
    st.caption(
        f"시총 1000억↑ 종목 고정 샘플 {200}개 대상 (random_state=42, 재현 가능) / "
        "신호 발생 다음날 시가(+슬리피지 0.1%) 매수 / 익절·손절·기간만료 시 청산 / 복리 MDD 기준 / "
        "스캔 탭(scanner.py)과 동일한 추세·눌림·거래량·RSI 필터 사용 (단, 기관/외국인 수급 필터는 "
        "과거 데이터 미제공으로 제외 — 실제 라이브 전략 승률은 이 결과 이상일 가능성)"
    )

    col1, col2, col3 = st.columns(3)
    with col1:
        bt_strategy = st.selectbox(
            "전략", ["day", "swing"],
            format_func=lambda x: "단기 눌림목(MA20)" if x == "day" else "스윙 눌림목(MA60)"
        )
    with col2:
        bt_months = st.selectbox("기간", [1, 3, 6], index=1, format_func=lambda x: f"{x}개월")
    with col3:
        bt_market = st.selectbox("시장", ["KOSPI", "KOSDAQ"], key="bt_market")

    if bt_strategy == "day":
        st.info("익절/손절: 신호일 종가 ± ATR×2.0/1.0 (scanner.py와 동일, 종목마다 다름) / 최대 보유 5거래일")
    else:
        st.info("익절/손절: 신호일 종가 ± ATR×3.0/1.5 (scanner.py와 동일, 종목마다 다름) / 최대 보유 10거래일")

    if st.button("🔬 백테스트 실행", key="btn_backtest"):
        with st.spinner(f"백테스트 중... ({bt_months}개월 / 랜덤 200종목)"):
            result = run_backtest(bt_strategy, bt_months, bt_market)

        if not result:
            st.warning("백테스트 결과가 없습니다. 데이터를 확인해 주세요.")
        else:
            win_rate = result["승률(%)"]
            expectancy = result["기대값(%)"]

            if win_rate >= 70:
                st.success(f"승률 {win_rate}% — 목표 달성 ✅")
            elif win_rate >= 60:
                st.warning(f"승률 {win_rate}% — 조건 강화 필요")
            else:
                st.error(f"승률 {win_rate}% — 전략 재검토 필요")

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("총 거래수", result["총 거래수"])
            m2.metric("승률", f"{win_rate}%")
            m3.metric(
                "기대값",
                f"{expectancy}%",
                delta="양수=수익" if expectancy > 0 else "음수=손실",
                delta_color="normal" if expectancy > 0 else "inverse",
            )
            m4.metric("MDD", f"{result['MDD(%)']}%", delta_color="inverse")

            st.divider()
            col_a, col_b = st.columns(2)
            with col_a:
                st.metric("평균 수익(익절)", f"{result['평균 수익(%)']}%")
                st.metric("익절 횟수", result["익절"])
            with col_b:
                st.metric("평균 손실(손절+만료)", f"{result['평균 손실(%)']}%")
                st.metric("손절+만료 횟수", result["손절+만료"])

            if result.get("trades"):
                with st.expander("트레이드 상세 내역 보기"):
                    df_trades = pd.DataFrame(result["trades"])
                    st.dataframe(
                        df_trades[["ticker", "result", "profit_pct", "hold_days"]].rename(columns={
                            "ticker": "종목코드",
                            "result": "결과",
                            "profit_pct": "수익률(%)",
                            "hold_days": "보유일",
                        }),
                        use_container_width=True,
                        hide_index=True,
                    )

                feature_cols = [
                    ("rsi", "RSI"),
                    ("pullback_pct", "눌림률(%)"),
                    ("vol_ratio", "거래량비율(3일/직전20일)"),
                    ("drawdown_from_high", "20일 고점 대비 하락률(%)"),
                    ("down_days", "최근 하락일수"),
                ]
                has_features = all(c in df_trades.columns for c, _ in feature_cols)
                if has_features:
                    with st.expander("진입 조건 구간별 WIN율 분석 (어떤 조건에서 더 잘 맞았는지)"):
                        df_trades["is_win"] = (df_trades["result"] == "익절").astype(int)
                        for col, label in feature_cols:
                            n_unique = df_trades[col].nunique()
                            table = calc_feature_distribution(df_trades, col, bins=min(5, n_unique) if n_unique > 1 else 1)
                            if table.empty:
                                continue
                            st.caption(label)
                            st.dataframe(table, use_container_width=True, hide_index=True)

    st.divider()
    st.subheader("🧪 익절/손절 상한 그리드 검증 (단기)")
    st.caption(
        "신호는 한 번만 찾고 익절·손절 퍼센트 상한 조합만 바꿔 비교합니다. "
        "평가 기간을 앞 2/3(학습)·뒤 1/3(검증)로 나눠, 학습에서만 좋고 검증에서 무너지는 조합은 걸러서 보세요. "
        "수급 필터는 제외된 결과입니다."
    )
    g1, g2, g3 = st.columns(3)
    with g1:
        grid_months = st.selectbox("기간", [12, 24], index=1, format_func=lambda x: f"{x}개월", key="grid_months")
    with g2:
        grid_sample = st.selectbox("종목 수", [200, 400, 600], index=1, key="grid_sample")
    with g3:
        grid_markets_label = st.selectbox("시장", ["KOSPI+KOSDAQ", "KOSPI", "KOSDAQ"], key="grid_market")

    if st.button("🧪 그리드 검증 실행", key="btn_grid"):
        grid_markets = ["KOSPI", "KOSDAQ"] if grid_markets_label == "KOSPI+KOSDAQ" else [grid_markets_label]
        with st.spinner(f"그리드 검증 중... ({grid_months}개월 / {grid_sample}종목 / {grid_markets_label}) — 수 분 걸릴 수 있습니다"):
            df_grid = run_backtest_grid(grid_months, grid_markets, grid_sample)

        if df_grid.empty:
            st.warning("그리드 검증 결과가 없습니다. 데이터를 확인해 주세요.")
        else:
            st.caption("현재 v4 = 익절 8% / 손절 5%, v3 규칙 = 익절 없음 / 손절 5%. 학습 기대값 순으로 정렬.")
            st.dataframe(
                df_grid.sort_values("학습 기대값(%)", ascending=False),
                use_container_width=True,
                hide_index=True,
            )

    st.divider()
    st.subheader("🔬 신호 우위 검증 (Edge study)")
    st.caption(
        "익절·손절을 빼고 '신호일에 사서 5일 보유'했을 때 시장 평균보다 나은지 먼저 봅니다. "
        "시장 대비 초과 = 그날 전체 종목 평균을 뺀 수익률(약세장 영향 제거). "
        "판단 기준(사전 고정): 신호일 초과수익이 비용(약 0.33%)을 넘고, t값 2 이상이며, 학습·검증 구간 모두 같은 방향일 것. "
        "수급 필터는 제외된 결과입니다."
    )
    e1, e2, e3 = st.columns(3)
    with e1:
        edge_months = st.selectbox("기간", [12, 24], index=1, format_func=lambda x: f"{x}개월", key="edge_months")
    with e2:
        edge_sample = st.selectbox("종목 수", [200, 400, 600], index=1, key="edge_sample")
    with e3:
        edge_markets_label = st.selectbox("시장", ["KOSPI+KOSDAQ", "KOSPI", "KOSDAQ"], key="edge_market")

    if st.button("🔬 신호 우위 검증 실행", key="btn_edge"):
        edge_markets = ["KOSPI", "KOSDAQ"] if edge_markets_label == "KOSPI+KOSDAQ" else [edge_markets_label]
        with st.spinner(f"신호 우위 검증 중... ({edge_months}개월 / {edge_sample}종목 / {edge_markets_label})"):
            edge = run_edge_study(edge_months, edge_markets, edge_sample)

        if not edge:
            st.warning("검증 결과가 없습니다. 데이터를 확인해 주세요.")
        else:
            st.caption("표본 요약")
            st.table(edge["meta"])
            st.markdown("**① 신호일 vs 기준선 (5일 보유, 익절·손절 없음)**")
            st.table(edge["headline"])
            st.markdown("**② 피처별 예측력 (IC: 순위상관, 5일 후 시장대비 초과수익 기준)** — 평균 IC가 ±2% 이상, |t| 2 이상, 학습·검증 부호가 같으면 의미 있는 후보")
            st.table(edge["ic"])
            st.markdown("**③ 장세별 (시장 폭: MA60 위 종목 비율 3분위)**")
            st.table(edge["regime"])

    st.divider()
    st.subheader("🧪 변형 신호 검증 (사전 등록 21개 검정)")
    st.caption(
        "변형 신호 7종 × 보유 5·10·20일을 같은 틀로 비교합니다. 거래 가능 종목(20일 평균 거래대금 50억↑)만 대상, "
        "시장 대비 초과수익에서 비용 0.33%를 뺀 값으로 판단합니다. "
        "합격 = 비용후 초과 > 0 · 비용후 t값 ≥ 3(다중검정 보정) · 학습/검증 구간 모두 > 0. 수급 필터는 제외."
    )
    v1c, v2c, v3c, v4c = st.columns(4)
    with v1c:
        var_months = st.selectbox("기간", [12, 24, 36, 60], index=1, format_func=lambda x: f"{x}개월", key="var_months")
    with v2c:
        var_exclude = st.selectbox(
            "최근 제외", [0, 24], index=0, format_func=lambda x: "없음" if x == 0 else f"최근 {x}개월 제외", key="var_exclude"
        )
    with v3c:
        var_sample = st.selectbox("종목 수", [200, 300, 400, 600], index=2, key="var_sample")
    with v4c:
        var_markets_label = st.selectbox("시장", ["KOSPI+KOSDAQ", "KOSPI", "KOSDAQ"], key="var_market")

    if st.button("🧪 변형 신호 검증 실행", key="btn_variant"):
        var_markets = ["KOSPI", "KOSDAQ"] if var_markets_label == "KOSPI+KOSDAQ" else [var_markets_label]
        with st.spinner(f"변형 신호 검증 중... ({var_months}개월, 최근 {var_exclude}개월 제외 / {var_sample}종목 / {var_markets_label})"):
            variant = run_variant_study(var_months, var_markets, var_sample, var_exclude)

        if not variant:
            st.warning("검증 결과가 없습니다. 데이터를 확인해 주세요.")
        else:
            st.caption("표본 요약")
            st.table(variant["meta"])
            st.markdown("**시장(거래 가능 종목 평균) 기준선**")
            st.table(variant["market"])
            st.markdown("**변형별 결과 (시장 대비 초과수익, 비용 0.33% 반영)**")
            st.table(variant["variants"])

# 검증 탭
with tab_verify:
    st.subheader("전략 검증")

    if not is_configured():
        st.warning("Google Sheets가 연동되지 않았습니다. Streamlit Cloud Secrets에 `gcp_service_account`를 설정해 주세요.")
    else:
        btn_col1, btn_col2 = st.columns(2)

        with btn_col1:
            if st.button("🔄 결과 업데이트", key="btn_update"):
                with st.spinner("미완료 종목 결과 자동 판정 중..."):
                    n, err = update_results()
                if err:
                    st.error(f"업데이트 오류: {err}")
                elif n > 0:
                    load_history.clear()
                    st.success(f"{n}개 종목 결과 업데이트 완료")
                else:
                    st.info("업데이트할 항목이 없습니다.")

        with btn_col2:
            if st.button("🔭 전략 분석 실행", key="btn_analysis", type="primary"):
                df_for_analysis = load_history()
                if "strategy_ver" in df_for_analysis.columns:
                    latest_ver = df_for_analysis["strategy_ver"].dropna()
                    if not latest_ver.empty:
                        df_for_analysis = df_for_analysis[df_for_analysis["strategy_ver"] == latest_ver.iloc[-1]]
                if df_for_analysis.empty:
                    st.warning("히스토리 데이터가 없습니다. 스캔을 먼저 실행해 주세요.")
                else:
                    with st.spinner("분석 중... LOSS/EXPIRED 종목별 OHLCV 조회 포함, 수십 초 소요될 수 있습니다."):
                        report, analysis_err = run_full_analysis(df_for_analysis)
                    if analysis_err:
                        st.warning(analysis_err)
                    else:
                        with st.spinner("Sheets에 리포트 저장 중..."):
                            tab_name, save_err = save_analysis_report(report)
                        if save_err:
                            st.error(f"Sheets 저장 오류: {save_err}")
                        else:
                            st.success(f"분석 완료! Sheets '{tab_name}' 탭에 저장되었습니다.")
                        # 요약 결과 표시
                        s = report["overall_stats"]
                        a1, a2, a3 = st.columns(3)
                        a1.metric("승률", f"{s['win_rate']:.1f}%")
                        a2.metric("기대값", f"{s['expectancy']:+.2f}%")
                        a3.metric("핵심 권고", f"{len(report['recommendations'])}건")
                        for rec in report["recommendations"]:
                            st.info(
                                f"[{rec['priority']}순위] **{rec['param']}**: "
                                f"{rec['current']} → {rec['suggested']} "
                                f"({rec['reason']})"
                            )

        df_hist = load_history()

        # 전략 버전 필터
        if not df_hist.empty and "strategy_ver" in df_hist.columns:
            versions = ["전체"] + sorted(df_hist["strategy_ver"].dropna().unique().tolist(), reverse=True)
            sel_ver = st.selectbox("전략 버전 필터", versions, key="ver_filter")
            if sel_ver != "전체":
                df_hist = df_hist[df_hist["strategy_ver"] == sel_ver]

        if df_hist.empty:
            st.info("저장된 히스토리가 없습니다. 스캔을 먼저 실행해 주세요.")
        else:
            df_done = df_hist[df_hist["result"].isin(["WIN", "LOSS", "EXPIRED"])].copy()

            n_total   = len(df_hist)
            n_done    = len(df_done)
            n_pending = df_hist["result"].apply(lambda x: str(x).strip() in ("", "PENDING", "None")).sum()
            n_error   = (df_hist["result"] == "ERROR").sum()

            sc1, sc2, sc3, sc4 = st.columns(4)
            sc1.metric("전체 기록", n_total)
            sc2.metric("완료 (WIN/LOSS/EXPIRED)", n_done)
            sc3.metric("대기 중 (PENDING)", n_pending)
            sc4.metric("오류 (ERROR)", n_error)

            if n_done == 0:
                st.info("아직 완료된 거래가 없습니다. 단기 전략은 스캔일 기준 5거래일, 스윙은 10거래일 이후 결과 업데이트를 실행해 주세요.")
            else:
                st.divider()

            if not df_done.empty:
                df_done["profit_pct"] = pd.to_numeric(df_done["profit_pct"], errors="coerce")

                st.subheader("전략 검증 통계 (전체 추천 기준)")
                wins      = (df_done["result"] == "WIN").sum()
                total     = len(df_done)
                win_rate  = round(wins / total * 100, 1)
                expectancy = round(df_done["profit_pct"].mean(), 2)

                c1, c2, c3, c4 = st.columns(4)
                c1.metric("총 신호수", total)
                c2.metric("승률", f"{win_rate}%")
                c3.metric("기대값", f"{expectancy}%",
                          delta="양수=수익" if expectancy > 0 else "음수=손실",
                          delta_color="normal" if expectancy > 0 else "inverse")
                c4.metric("평균 수익(WIN)", f"{round(df_done[df_done['result']=='WIN']['profit_pct'].mean(), 2)}%")

                df_actual = df_done[df_done["actual_buy"].astype(str).str.upper() == "Y"]
                if not df_actual.empty:
                    st.divider()
                    st.subheader("실거래 추적 (actual_buy=Y)")
                    wins_a     = (df_actual["result"] == "WIN").sum()
                    total_a    = len(df_actual)
                    wr_a       = round(wins_a / total_a * 100, 1)
                    expect_a   = round(df_actual["profit_pct"].mean(), 2)
                    ca1, ca2, ca3 = st.columns(3)
                    ca1.metric("실거래 횟수", total_a)
                    ca2.metric("실거래 승률", f"{wr_a}%")
                    ca3.metric("실거래 기대값", f"{expect_a}%",
                               delta_color="normal" if expect_a > 0 else "inverse")

            st.divider()
            st.subheader("전략 자가 진단")

            for strategy_name, strategy_label in [("day", "단기"), ("swing", "스윙")]:
                df_strat = df_done[df_done["strategy"] == strategy_name].copy()
                n = len(df_strat)
                st.markdown(f"**{strategy_label} 전략** — {n}건 완료")
                if n < 30:
                    st.info(f"판단 시작까지 {30 - n}건 더 필요 (최소 30건)")
                    continue

                diag = evaluate_strategy(df_strat)
                score   = diag["score"]
                verdict = diag["verdict"]

                col_score, col_bars = st.columns([1, 2])
                with col_score:
                    delta_txt = "✅ 합격" if verdict == "합격" else ("⚠️ 경고" if verdict == "경고" else "❌ 재검토")
                    delta_clr = "normal" if verdict == "합격" else ("off" if verdict == "경고" else "inverse")
                    st.metric("종합 점수", f"{score}점", delta=delta_txt, delta_color=delta_clr)

                with col_bars:
                    bd = diag["breakdown"]
                    for label, key in [("승률", "win_rate"), ("기대값", "expected_value"), ("MDD", "mdd"), ("손익비", "pl_ratio")]:
                        item = bd[key]
                        st.caption(f"{label}  {item['score']}/{item['max']}점  (현재 {item['value']})")
                        st.progress(item["score"] / item["max"] if item["max"] > 0 else 0)

                if diag["weak_points"]:
                    msg = "  \n".join(f"• {p}" for p in diag["weak_points"])
                    if verdict == "재검토":
                        st.error(msg)
                    else:
                        st.warning(msg)

            st.divider()
            st.subheader("추천 히스토리")
            if "ticker" in df_hist.columns:
                df_hist = df_hist.copy()

                def _fmt_ticker(x: object) -> str:
                    if not pd.notna(x):
                        return ""
                    s = str(x).strip()
                    if s in ("", "None", "nan"):
                        return ""
                    try:
                        return str(int(float(s))).zfill(6)
                    except (ValueError, OverflowError):
                        return s

                df_hist["ticker"] = df_hist["ticker"].apply(_fmt_ticker)

            # 필터 컨트롤
            f1, f2, f3, f4 = st.columns(4)
            sel_strategy = f1.selectbox("전략", ["전체", "단기", "스윙"], key="hist_strategy")
            sel_market   = f2.selectbox("시장", ["전체", "KOSPI", "KOSDAQ"], key="hist_market")
            sel_result   = f3.selectbox("결과", ["전체", "WIN", "LOSS", "EXPIRED", "PENDING"], key="hist_result")
            sel_period   = f4.selectbox("기간", ["전체", "최근 30일", "최근 60일", "최근 90일"], key="hist_period")

            # 필터 적용
            df_disp = df_hist.copy()
            strategy_map = {"단기": "day", "스윙": "swing"}
            if sel_strategy != "전체":
                df_disp = df_disp[df_disp["strategy"] == strategy_map[sel_strategy]]
            if sel_market != "전체":
                df_disp = df_disp[df_disp["market"] == sel_market]
            if sel_result != "전체":
                if sel_result == "PENDING":
                    df_disp = df_disp[df_disp["result"].apply(
                        lambda x: str(x).strip() in ("", "PENDING", "None")
                    )]
                else:
                    df_disp = df_disp[df_disp["result"] == sel_result]
            if sel_period != "전체":
                days_map = {"최근 30일": 30, "최근 60일": 60, "최근 90일": 90}
                cutoff = (pd.Timestamp.today() - pd.Timedelta(days=days_map[sel_period])).strftime("%Y%m%d")
                df_disp = df_disp[df_disp["scan_date"].astype(str) >= cutoff]

            # 최신순 정렬
            df_disp = df_disp.sort_values("scan_date", ascending=False)

            # 핵심 컬럼 / 상세 컬럼 분리
            show_detail = st.checkbox("상세 컬럼 보기", key="hist_detail")
            base_cols  = ["scan_date", "strategy", "market", "ticker", "name",
                          "buy_price", "take_profit", "stop_loss", "result", "profit_pct"]
            extra_cols = ["actual_buy", "entry_price", "risk_reward", "pullback_pct", "hold_days", "inst_days", "foreign_days"]
            display_cols = base_cols + (extra_cols if show_detail else [])
            df_disp = df_disp[[c for c in display_cols if c in df_disp.columns]]

            st.caption(f"총 {len(df_hist)}건 중 {len(df_disp)}건 표시")

            col_rename = {
                "scan_date": "스캔일", "strategy": "전략", "market": "시장",
                "ticker": "종목코드", "name": "종목명",
                "buy_price": "매수참고가", "entry_price": "진입가",
                "take_profit": "익절가", "stop_loss": "손절가",
                "risk_reward": "손익비", "pullback_pct": "눌림(%)",
                "inst_days": "기관", "foreign_days": "외국인",
                "result": "결과", "profit_pct": "수익률(%)", "hold_days": "보유일",
                "actual_buy": "실거래",
            }
            df_renamed = df_disp.rename(columns=col_rename)

            _result_colors: dict[str, str] = {
                "WIN":     "background-color: #155724; color: #d4edda; font-weight: bold",
                "LOSS":    "background-color: #721c24; color: #f8d7da; font-weight: bold",
                "EXPIRED": "background-color: #383d41; color: #e2e3e5; font-weight: bold",
                "PENDING": "background-color: #856404; color: #fff3cd; font-weight: bold",
            }

            def _color_result(val: object) -> str:
                return _result_colors.get(str(val), "")

            price_cols = [c for c in ["매수참고가", "진입가", "익절가", "손절가"] if c in df_renamed.columns]
            pct_cols   = [c for c in ["수익률(%)", "눌림(%)"] if c in df_renamed.columns]
            num_cols   = price_cols + pct_cols + (["손익비"] if "손익비" in df_renamed.columns else [])
            for c in num_cols:
                df_renamed[c] = pd.to_numeric(df_renamed[c], errors="coerce")

            def _price_fmt(x: object) -> str:
                try:
                    return f"{float(x):,.0f}"  # type: ignore[arg-type]
                except (ValueError, TypeError):
                    return "-"

            def _pct_fmt(x: object) -> str:
                try:
                    return f"{float(x):.2f}"  # type: ignore[arg-type]
                except (ValueError, TypeError):
                    return "-"

            def _rr_fmt(x: object) -> str:
                try:
                    return f"{float(x):.1f}"  # type: ignore[arg-type]
                except (ValueError, TypeError):
                    return "-"

            fmt: dict[str, object] = {c: _price_fmt for c in price_cols}
            fmt.update({c: _pct_fmt for c in pct_cols})
            if "손익비" in df_renamed.columns:
                fmt["손익비"] = _rr_fmt

            result_col = "결과"
            if result_col in df_renamed.columns:
                styled = df_renamed.style.map(_color_result, subset=[result_col]).format(fmt)
                st.dataframe(styled, use_container_width=True, hide_index=True)
            else:
                st.dataframe(df_renamed.style.format(fmt), use_container_width=True, hide_index=True)

# ── 코인 단기 탭 ─────────────────────────────────────────────────────────────
with tab_coin_day:
    render_btc_banner()
    st.subheader("코인 단기 — MA20 눌림목 스캔")

    render_coin_scan_time(st.session_state.last_scan_coin_day_time)

    allow_neutral_day = st.checkbox(
        "BTC 중립 시장도 허용 (신호 증가, 리스크 상승)",
        key="allow_neutral_coin_day",
    )

    if not _COIN_SCANNER_OK:
        st.error(f"coin_scanner 로드 실패: {_COIN_SCANNER_ERR}")
    else:
        if st.button("🔍 코인 단기 스캔", key="btn_coin_day"):
            with st.spinner("코인 스캔 중..."):
                st.session_state.df_coin_day = scan_coin_day(allow_neutral=allow_neutral_day)
                st.session_state.last_scan_coin_day_time = datetime.now()
                st.session_state.debug_coin_day = scan_coin_day_debug(allow_neutral=allow_neutral_day)

    df_coin_day = st.session_state.df_coin_day

    if df_coin_day.empty:
        st.info("스캔을 실행하거나, BTC 방향 조건 미충족으로 신호 없음")
    else:
        st.success(f"✅ 상위 {len(df_coin_day)}개 코인 발견")
        for _, row in df_coin_day.iterrows():
            render_coin_card(row)

        st.divider()
        if is_coin_configured():
            scan_date_str = datetime.now().strftime("%Y-%m-%d")
            if st.button("💾 Sheets에 저장", key="save_coin_day"):
                ok, err, saved, skipped = save_coin_scan_results(df_coin_day, "day", scan_date_str)
                if ok:
                    st.success(f"저장 완료 — {saved}건 저장, {skipped}건 중복 스킵")
                else:
                    st.error(f"저장 실패: {err}")
        else:
            st.caption("⚙️ gcp_service_account secrets 미설정 — Sheets 저장 불가")

        with st.expander("📋 전체 스캔 결과"):
            display_cols = ["ticker", "close", "take_profit", "stop_loss", "risk_reward", "pullback_pct", "rsi", "volume_24h"]
            available = [c for c in display_cols if c in df_coin_day.columns]
            st.dataframe(df_coin_day[available], use_container_width=True)

    render_coin_filter_debug(st.session_state.debug_coin_day)


# ── 코인 스윙 탭 ─────────────────────────────────────────────────────────────
with tab_coin_swing:
    render_btc_banner()
    st.subheader("코인 스윙 — MA60 눌림목 스캔")

    render_coin_scan_time(st.session_state.last_scan_coin_swing_time)

    allow_neutral_swing = st.checkbox(
        "BTC 중립 시장도 허용 (신호 증가, 리스크 상승)",
        key="allow_neutral_coin_swing",
    )

    if not _COIN_SCANNER_OK:
        st.error(f"coin_scanner 로드 실패: {_COIN_SCANNER_ERR}")
    else:
        if st.button("🔍 코인 스윙 스캔", key="btn_coin_swing"):
            with st.spinner("코인 스캔 중..."):
                st.session_state.df_coin_swing = scan_coin_swing(allow_neutral=allow_neutral_swing)
                st.session_state.last_scan_coin_swing_time = datetime.now()
                st.session_state.debug_coin_swing = scan_coin_swing_debug(allow_neutral=allow_neutral_swing)

    df_coin_swing = st.session_state.df_coin_swing

    if df_coin_swing.empty:
        st.info("스캔을 실행하거나, BTC 방향 조건 미충족으로 신호 없음")
    else:
        st.success(f"✅ 상위 {len(df_coin_swing)}개 코인 발견")
        for _, row in df_coin_swing.iterrows():
            render_coin_card(row)

        st.divider()
        if is_coin_configured():
            scan_date_str = datetime.now().strftime("%Y-%m-%d")
            if st.button("💾 Sheets에 저장", key="save_coin_swing"):
                ok, err, saved, skipped = save_coin_scan_results(df_coin_swing, "swing", scan_date_str)
                if ok:
                    st.success(f"저장 완료 — {saved}건 저장, {skipped}건 중복 스킵")
                else:
                    st.error(f"저장 실패: {err}")
        else:
            st.caption("⚙️ gcp_service_account secrets 미설정 — Sheets 저장 불가")

        with st.expander("📋 전체 스캔 결과"):
            display_cols = ["ticker", "close", "take_profit", "stop_loss", "risk_reward", "pullback_pct", "rsi", "volume_24h"]
            available = [c for c in display_cols if c in df_coin_swing.columns]
            st.dataframe(df_coin_swing[available], use_container_width=True)

    render_coin_filter_debug(st.session_state.debug_coin_swing)


# ── 코인 검증 탭 ─────────────────────────────────────────────────────────────
with tab_coin_verify:
    st.subheader("코인 매매 검증")

    if not is_coin_configured():
        st.warning("gcp_service_account secrets 미설정 — Sheets 연동 불가")
    else:
        if st.button("🔄 결과 자동 판정 (PENDING → WIN/LOSS/EXPIRED)", key="btn_coin_update"):
            with st.spinner("판정 중..."):
                updated, err = update_coin_results()
            if err:
                st.error(f"오류: {err}")
            else:
                st.success(f"{updated}건 업데이트 완료")
                st.cache_data.clear()

        df_coin_hist = load_coin_history()

        if df_coin_hist.empty:
            st.info("저장된 코인 매매 데이터 없음")
        else:
            df_coin_done = df_coin_hist[df_coin_hist["result"].isin(["WIN", "LOSS", "EXPIRED"])].copy()
            df_coin_pending = df_coin_hist[df_coin_hist["result"].apply(
                lambda x: str(x).strip() in ("", "PENDING", "None")
            )]

            col1, col2, col3, col4 = st.columns(4)
            col1.metric("총 신호", len(df_coin_hist))
            col2.metric("완료", len(df_coin_done))
            col3.metric("대기중", len(df_coin_pending))

            if len(df_coin_done) > 0:
                df_coin_done["profit_pct"] = pd.to_numeric(
                    df_coin_done["profit_pct"], errors="coerce"
                ).fillna(0)
                wins = (df_coin_done["result"] == "WIN").sum()
                win_rate = wins / len(df_coin_done) * 100
                ev = df_coin_done["profit_pct"].mean()
                col4.metric("승률", f"{win_rate:.1f}%")

                c1, c2 = st.columns(2)
                c1.metric("기대값 (per trade)", f"{ev:+.2f}%")

                if len(df_coin_done) >= 30:
                    st.divider()
                    st.subheader("📊 전략 자가 진단")
                    result = evaluate_coin_strategy(df_coin_done)
                    score = int(result["score"])
                    verdict = str(result["verdict"])
                    verdict_color = "🟢" if verdict == "합격" else "🟡" if verdict == "경고" else "🔴"
                    st.metric("전략 점수", f"{score}/100", delta=f"{verdict_color} {verdict}")

                    bd = result["breakdown"]
                    b1, b2, b3, b4 = st.columns(4)
                    b1.metric("승률 점수", f"{bd['win_rate']['score']}/{bd['win_rate']['max']}", delta=f"{bd['win_rate']['value']}%")
                    b2.metric("기대값 점수", f"{bd['expected_value']['score']}/{bd['expected_value']['max']}", delta=f"{bd['expected_value']['value']}%")
                    b3.metric("MDD 점수", f"{bd['mdd']['score']}/{bd['mdd']['max']}", delta=f"{bd['mdd']['value']}%")
                    b4.metric("손익비 점수", f"{bd['pl_ratio']['score']}/{bd['pl_ratio']['max']}", delta=str(bd['pl_ratio']['value']))

                    weak_points = result.get("weak_points", [])
                    if isinstance(weak_points, list) and weak_points:
                        st.warning("개선 필요: " + " / ".join(weak_points))
                else:
                    st.info(f"전략 점수는 완료 30건 이상 필요 (현재 {len(df_coin_done)}건)")

            st.divider()
            st.subheader("📋 히스토리")

            fc1, fc2, fc3 = st.columns(3)
            strategy_filter = fc1.selectbox("전략", ["전체", "day", "swing"], key="coin_hist_strategy")
            result_filter = fc2.selectbox("결과", ["전체", "PENDING", "WIN", "LOSS", "EXPIRED"], key="coin_hist_result")
            actual_buy_filter = fc3.selectbox("실매매", ["전체", "Y", "N"], key="coin_hist_actual")

            df_coin_disp = df_coin_hist.copy()

            if strategy_filter != "전체":
                df_coin_disp = df_coin_disp[df_coin_disp["strategy"] == strategy_filter]
            if result_filter != "전체":
                if result_filter == "PENDING":
                    df_coin_disp = df_coin_disp[df_coin_disp["result"].apply(
                        lambda x: str(x).strip() in ("", "PENDING", "None")
                    )]
                else:
                    df_coin_disp = df_coin_disp[df_coin_disp["result"] == result_filter]
            if actual_buy_filter != "전체" and "actual_buy" in df_coin_disp.columns:
                df_coin_disp = df_coin_disp[
                    df_coin_disp["actual_buy"].astype(str).str.upper() == actual_buy_filter
                ]

            _coin_result_colors: dict[str, str] = {
                "WIN":     "background-color: #155724; color: #d4edda; font-weight: bold",
                "LOSS":    "background-color: #721c24; color: #f8d7da; font-weight: bold",
                "EXPIRED": "background-color: #383d41; color: #e2e3e5; font-weight: bold",
                "PENDING": "background-color: #856404; color: #fff3cd; font-weight: bold",
            }

            def _color_coin_result(val: object) -> str:
                return _coin_result_colors.get(str(val), "")

            if "result" in df_coin_disp.columns:
                styled = df_coin_disp.style.map(_color_coin_result, subset=["result"])
                st.dataframe(styled, use_container_width=True, hide_index=True)
            else:
                st.dataframe(df_coin_disp, use_container_width=True, hide_index=True)


st.divider()
st.markdown("""
## 📓 K-QUANT TRACKER 사용 규칙

> *"이 스캐너를 손에 넣은 자는 시장을 신의 시점으로 바라볼 수 있다.
> 단, 규칙을 어기는 자는 시장이 반드시 심판한다."*

---

**제 1 규칙** — 추천 종목은 **다음날 시초가 ±1% 이내**에서만 진입하라. 그 선을 넘어 쫓아가는 것은 이미 진 싸움이다.

**제 2 규칙** — **KOSPI 경고가 뜬 날**은 포지션을 반으로 줄여라. 지수가 흔들리는 날, 개별 신호는 노이즈다.

**제 3 규칙** — **손절가에 닿는 순간 즉시 매도**하라. "조금만 더..." 라고 생각하는 순간 그것은 전략이 아니라 감정이다.

**제 4 규칙** — 단기 **5일**, 스윙 **10일**. 기간이 끝나면 미련 없이 청산하라. 시간은 곧 기회비용이다.

**제 5 규칙** — 검증 탭 **자가 진단 60점 미만**이 되면 신규 진입을 즉시 멈춰라. 데이터는 거짓말하지 않는다.

---

**[ 시나리오: 완벽한 하루 ]**
> KOSPI 경고 없음. 베스트 3 중 손익비 2.3, 기관 3일 연속 순매수. 다음날 시초가 진입 → 익절 → Sheets에 Y 기입. 30건이 쌓이면 검증 탭을 열어라. 점수가 82점이라면, 전략은 살아있다.

**[ 시나리오: 손절하는 날 ]**
> 손절가에 닿는다. 손이 멈칫한다. — 그 순간 제 3 규칙을 떠올려라. 즉시 매도. 손실 -2%는 실패가 아니다. 전략이 설계대로 작동한 것이다.

**[ 시나리오: 전략을 바꿔야 할 때 ]**
> 자가 진단 54점. 신규 진입을 멈추고 백테스트로 파라미터를 바꿔라. 점수가 80점을 회복하기 전까지 실전은 없다. 규율 없는 자에게 시장은 자비를 베풀지 않는다.
""")


# 모의추적 탭 (저변동·고점근접·추세, 20거래일 보유 — 실제 매매 없음)
with tab_paper:
    st.subheader("📡 모의 추적: 저변동·고점근접·추세 (20거래일)")
    st.caption(
        "백테스트에서 방향은 일관됐지만 통계적으로 입증되지 않은 후보를 앞으로의 데이터로 검증합니다. 실제 매매는 하지 않습니다. "
        "매일 자동 스캔이 후보를 기록하고, 20거래일 뒤 '다음날 시가 매수 → 20거래일째 종가 청산' 수익률을 "
        "같은 기간 시장지수(KOSPI/KOSDAQ) 수익률과 비교해 비용(0.33%) 반영 초과수익으로 판정합니다."
    )

    if not is_configured():
        st.warning("Google Sheets가 연동되지 않았습니다. Streamlit Cloud Secrets에 `gcp_service_account`를 설정해 주세요.")
    else:
        if st.button("🔄 모의추적 결과 업데이트", key="btn_paper_update"):
            with st.spinner("20거래일이 지난 후보 판정 중..."):
                n_judged, paper_err = update_paper_results()
            if paper_err:
                st.error(f"업데이트 오류: {paper_err}")
            else:
                load_paper_history.clear()
                st.success(f"{n_judged}건 판정 완료")

        df_paper = load_paper_history()
        if df_paper.empty:
            st.info("아직 기록된 후보가 없습니다. 다음 자동 스캔부터 쌓입니다.")
        else:
            paper_stats = summarize_paper(df_paper)
            c1, c2, c3 = st.columns(3)
            c1.metric("총 추적", int(paper_stats["총 추적"]))
            c2.metric("판정 완료", int(paper_stats["판정 완료"]))
            c3.metric("대기 중", int(paper_stats["대기"]))

            if paper_stats["판정 완료"] > 0:
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("평균 수익률", f"{paper_stats['평균 수익률(%)']}%")
                m2.metric("평균 시장지수", f"{paper_stats['평균 시장지수(%)']}%")
                m3.metric("비용후 초과", f"{paper_stats['평균 비용후 초과(%)']}%")
                m4.metric("초과 플러스 비율", f"{paper_stats['초과 플러스 비율(%)']}%")
                t_val = paper_stats["t값(28일 블록)"]
                st.caption(
                    "t값(28일 블록): " + ("계산 가능한 블록이 5개 미만이라 아직 표시되지 않습니다." if pd.isna(t_val) else f"{t_val}")
                    + "  ·  판단 기준: 비용후 초과 > 0 이고 t값 ≥ 2 (표본 30건 이상, 최소 6개월 관찰 권장)"
                )
            else:
                st.info("첫 판정은 가장 오래된 후보의 20거래일이 지난 뒤(약 한 달 후)부터 가능합니다.")

            show_cols = ["scan_date", "ticker", "name", "market", "close", "atr_pct", "drawdown20",
                         "entry_date", "exit_date", "ret_pct", "bench_ret_pct", "net_excess_pct", "result"]
            st.dataframe(
                df_paper[[c for c in show_cols if c in df_paper.columns]].iloc[::-1],
                use_container_width=True,
                hide_index=True,
            )


# 아이디어 탭 (매출은 늘고 차트는 빠진 종목 후보 — 매주 자동 발굴, 추천 아님)
with tab_ideas:
    st.subheader("💡 아이디어: 매출은 늘고 차트는 빠진 종목 후보")
    st.warning(
        "**추천이 아닙니다.** 매주 자동으로 찾은 '조건 통과 목록'이며, 아래 체크리스트는 사용자 기준에 얼마나 맞는지 보여 주는 참고용입니다. "
        "이 기준이 수익으로 이어지는지는 아직 검증되지 않았습니다(성적은 아래에 쌓입니다). 사기 전에 사업 내용·공시·이익의 질을 직접 확인하세요."
    )

    if not is_configured():
        st.warning("Google Sheets가 연동되지 않았습니다. Streamlit Cloud Secrets에 `gcp_service_account`를 설정해 주세요.")
    else:
        df_ideas = load_ideas_history()
        if df_ideas.empty:
            st.info("아직 기록된 후보가 없습니다. 다음 주간 자동 실행(일요일 저녁)부터 쌓입니다.")
        else:
            idea_dates = sorted(df_ideas["scan_date"].astype(str).unique(), reverse=True)
            picked_date = st.selectbox("기준일", idea_dates, format_func=lambda d: f"{d[:4]}-{d[4:6]}-{d[6:]}", key="ideas_date")
            day_ideas = df_ideas[df_ideas["scan_date"].astype(str) == picked_date].copy()

            checks = [checklist_for_row(r) for _, r in day_ideas.iterrows()]
            day_ideas["충족"] = [f"{c['met']}/{c['total']}" if c["total"] else "–" for c in checks]

            table_cols = {
                "name": "종목", "market": "시장", "충족": "충족", "rev_yoy": "매출 증가(전년동기, %)",
                "profit_q4": "흑자 분기(최근4)", "op_margin": "영업이익률(%)", "debt_ratio": "부채비율(%)", "roe": "ROE(%)",
                "per": "PER", "pbr": "PBR", "high52": "52주 고점 대비(%)", "vol60": "변동성(연, %)", "mcap_eok": "시총(억)",
            }
            shown = day_ideas.reindex(columns=list(table_cols))
            for col in ("rev_yoy", "profit_q4", "op_margin", "debt_ratio", "roe", "per", "pbr", "high52", "vol60", "mcap_eok"):
                shown[col] = pd.to_numeric(shown[col], errors="coerce").round(1)
            st.markdown(f"**후보 {len(day_ideas)}개** · 매출 증가율 순 정렬이며 평가 순위가 아닙니다. '충족'은 확인 가능한 기준 중 통과한 수입니다.")
            st.dataframe(shown.rename(columns=table_cols), use_container_width=True, hide_index=True)

            st.markdown("### 후보 상세 카드")
            chosen = st.selectbox("자세히 볼 종목", day_ideas["name"].tolist(), key="ideas_detail")
            row = day_ideas[day_ideas["name"] == chosen].iloc[0]
            check = checklist_for_row(row)
            st.markdown(f"**{chosen}** · 기준 {check['met']}/{check['total']}개 충족 (확인 가능한 항목 기준)")
            st.table(pd.DataFrame([
                {
                    "항목": it["항목"], "기준": it["기준"], "값": it["값"] or "정보 없음",
                    "결과": "✓" if it["충족"] is True else ("✗" if it["충족"] is False else "–"),
                }
                for it in check["items"]
            ]))

            card = fetch_company_card(str(row["ticker"]))
            dividend = card["dividend"] or "정보 없음"
            st.caption(
                f"기준일 {picked_date[:4]}-{picked_date[4:6]}-{picked_date[6:]} · 최근 확정 분기 {row.get('quarter', '')} · 배당수익률 {dividend}"
            )
            if card["summary"]:
                st.markdown("**회사 소개** " + card["summary"])
            st.markdown("**최근 뉴스**")
            idea_news = get_stock_news(str(row["ticker"]), 3)
            if idea_news:
                for n in idea_news:
                    st.markdown(f"- [{n['title']}]({n['url']}) `{n['date']}`")
            else:
                st.caption("뉴스를 불러오지 못했습니다.")
            st.caption("성장 테마에 해당하는지는 회사 소개와 뉴스를 보고 직접 판단하세요. 테마는 점수에 반영하지 않습니다.")

            with st.expander("조건과 읽는 법"):
                st.markdown(
                    "- **후보 조건:** 최근 확정 분기 매출이 전년 같은 분기보다 20% 이상 증가 · 52주 고점 대비 -20%~-50% · 최근 분기 영업이익 흑자 · "
                    "60일 변동성 상위 30%와 최근 20일 15% 이상 급등 종목, 우선주 제외 (금융주는 최대 5개, 부채비율 기준 미적용)\n"
                    "- **체크리스트(점수 아님):** 매출 성장 +30% · 최근 4분기 모두 흑자 · 부채비율 200% 이하 · 영업이익률 5% 이상 · "
                    "고점 대비 -20~-35%(완만하게 빠진 쪽) · 변동성 45% 이하. 값이 없으면 '–'로 두고 집계에서 제외합니다.\n"
                    "- **왜 변동성·급등을 거르나:** 10년 팩터 검증에서 변동성이 크고 복권처럼 급등한 종목이 이후 평균적으로 가장 부진했습니다(가장 견고한 결과).\n"
                    "- **한계:** 재무는 최근 5개 분기와 연간 값만 보며 과거 데이터로 이 기준을 검증하지 못했습니다. 업황·수급·밸류에이션·테마는 반영되지 않습니다. 투자 권유가 아닙니다."
                )

            st.markdown("**지금까지의 성적** (20·60거래일 뒤 시장지수 대비, 비용 0.33% 반영)")
            idea_stats = summarize_ideas(df_ideas)
            if idea_stats and any(s.get("판정 완료", 0) for s in idea_stats):
                st.table(pd.DataFrame(idea_stats))
                st.caption("t값은 28일 블록이 5개 이상 쌓여야 계산됩니다. 판단 기준: 비용후 초과 > 0, t값 ≥ 2, 표본 30건 이상, 최소 6개월 관찰.")
            else:
                st.info("아직 20거래일이 지난 후보가 없어 판정 전입니다. 첫 기록일로부터 약 한 달 뒤부터 쌓입니다.")

            st.markdown("**체크 충족 수별 성적** (충족 수가 많은 후보가 실제로 더 나은지 확인하는 용도)")
            by_check = summarize_by_checklist(df_ideas)
            if by_check and any(r.get("20일 판정 수", 0) or r.get("60일 판정 수", 0) for r in by_check):
                st.table(pd.DataFrame(by_check))
                st.caption("판정 수가 30건 미만이면 표본 부족으로 참고하지 마세요.")
            else:
                st.info("새 지표가 기록된 후보가 판정될 때(약 한 달 뒤)부터 표시됩니다.")
