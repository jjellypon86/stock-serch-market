from datetime import datetime, timedelta

import pandas as pd
import streamlit as st
import yaml

from utils import (
    add_atr,
    add_moving_averages,
    add_rsi,
    get_investor_flow,
    get_ohlcv,
    get_stock_listing,
)

with open("config.yaml") as _f:
    _cfg = yaml.safe_load(_f)

MIN_MARKET_CAP   = 100_000_000_000  # 시가총액 1000억 하한선 (소형주 수급 데이터 신뢰도)
DAY_MIN_TRADE    = 5_000_000_000   # 단기 거래대금 50억↑
SWING_MIN_TRADE  = 10_000_000_000  # 스윙 거래대금 100억↑

DAY_TP_MULT = _cfg["scanner"]["day"]["tp_mult"]
DAY_SL_MULT = _cfg["scanner"]["day"]["sl_mult"]
SWING_TP_MULT = _cfg["scanner"]["swing"]["tp_mult"]
SWING_SL_MULT = _cfg["scanner"]["swing"]["sl_mult"]


def _select_best3(df: pd.DataFrame) -> pd.DataFrame:
    """수급·손익비·눌림률·추세품질·RSI구간 가중 점수로 상위 3개 반환 (가중치는 config.yaml 참조)"""
    if df.empty:
        return df
    df = df.copy()
    w = _cfg["weights"]
    trend_score = df["vol_consec_drop"].astype(int) * w["trend_quality"]
    df["_score"] = (
        (df["inst_days"] + df["foreign_days"]) / 6 * w["supply"]
        + df["risk_reward"].clip(upper=3.0) / 3.0 * w["risk_reward"]
        + (1 - df["pullback_pct"].abs() / 5.0).clip(lower=0) * w["pullback"]
        + trend_score
        + df["rsi_score"] / 10.0 * w["rsi_score"]
    )
    return df.nlargest(3, "_score").drop(columns="_score").reset_index(drop=True)


def calc_net_profit(buy: float, sell: float, qty: int) -> float:
    """수수료(0.015%) + 거래세(0.2%) 반영 순수익"""
    return sell * qty * (1 - 0.00015 - 0.002) - buy * qty * (1 + 0.00015)


def _get_date_range(end_date: str, days: int = 60) -> str:
    return (datetime.strptime(end_date, "%Y%m%d") - timedelta(days=days)).strftime("%Y%m%d")


def _calc_exit_prices(
    close: float,
    atr: float,
    tp_mult: float,
    sl_mult: float,
    max_loss_pct: float = 1.0,
    max_profit_pct: float | None = None,
) -> tuple[int, int, float]:
    """
    익절/손절가 계산. 손절은 ATR 기반 폭과 종가 대비 퍼센트 상한(max_loss_pct) 중 더 타이트한 쪽 사용 —
    변동성 큰 종목에서 ATR×sl_mult가 과도하게 넓어져 손절이 늦게 걸리는 것을 방지.
    익절도 max_profit_pct가 있으면 ATR 기반 폭과 퍼센트 상한 중 더 가까운 쪽 사용 (None이면 ATR 기반 그대로).
    """
    tp = close + atr * tp_mult
    if max_profit_pct is not None:
        tp = min(tp, close * (1 + max_profit_pct))
    sl_atr = close - atr * sl_mult
    sl_cap = close * (1 - max_loss_pct)
    sl = max(sl_atr, sl_cap)
    rr = round((tp - close) / (close - sl), 2) if close > sl else 0.0
    return int(tp), int(sl), rr


def _count_down_days(df: pd.DataFrame, window: int) -> int:
    """최근 window일 중 하락일(종가 < 전일 종가) 수"""
    closes = df["종가"].iloc[-(window + 1):]
    return sum(
        1 for i in range(1, len(closes))
        if closes.iloc[i] < closes.iloc[i - 1]
    )


def scan_day_trading(date: str, market: str = "KOSPI") -> pd.DataFrame:
    """
    단기 눌림목 스캔 (MA20 기준)
    ① 종가 > MA20 > MA60 (단기 상승 추세)
    ② 최근 3일 중 하락일 >= 2 (눌림 발생)
    ③ 종가가 MA20 ±3% 이내 (지지선 근처)
    ④ 3일 평균 거래량 < 20일 평균 × 0.7 (매도 압력 약화)
    ⑤ 기관 OR 외국인 최근 3일 중 순매수 >= 2일
    """
    df_listing = get_stock_listing(market)
    if df_listing.empty:
        return pd.DataFrame()

    candidates = df_listing[
        (df_listing["market_cap"] >= MIN_MARKET_CAP) &
        (df_listing["거래대금"] >= DAY_MIN_TRADE)
    ].copy()

    if candidates.empty:
        return pd.DataFrame()

    results: list[dict] = []
    funnel: dict[str, int] = {}  # 단계별 탈락 수 (진단용 로그)
    progress = st.progress(0, text="단기 눌림목 스캔 중...")
    tickers = candidates.index.tolist()
    start = _get_date_range(date, days=150)  # MA60 확보

    for i, ticker in enumerate(tickers):
        progress.progress((i + 1) / len(tickers), text=f"분석 중: {ticker} ({i+1}/{len(tickers)})")

        df = get_ohlcv(ticker, start, date)
        if len(df) < 65:
            funnel["데이터부족"] = funnel.get("데이터부족", 0) + 1
            continue

        df = add_moving_averages(df)
        df = add_atr(df)
        df = add_rsi(df)
        df = df.dropna(subset=["MA20", "MA60", "ATR", "RSI"])

        if len(df) < 5:
            funnel["데이터부족"] = funnel.get("데이터부족", 0) + 1
            continue

        close = df["종가"].iloc[-1]
        ma20 = df["MA20"].iloc[-1]
        ma60 = df["MA60"].iloc[-1]

        # ① 중기 상승 추세 (MA60 위 유지, MA20 단기 이탈 허용)
        if not (close > ma60 and ma60 > df["MA60"].iloc[-2]):
            funnel["①MA60상승추세"] = funnel.get("①MA60상승추세", 0) + 1
            continue

        # ② 최근 3일 중 하락일 >= 2
        if len(df) < 4:
            continue
        if _count_down_days(df, window=3) < 2:
            funnel["②하락일<2"] = funnel.get("②하락일<2", 0) + 1
            continue

        # ③ MA20 ±band% 이내 (MA20 살짝 아래까지 허용)
        band_pct = _cfg["scanner"]["pullback_band"] * 100
        pullback_pct = (close - ma20) / ma20 * 100
        if not (-band_pct <= pullback_pct <= 1.0):
            funnel["③MA20근접"] = funnel.get("③MA20근접", 0) + 1
            continue

        # MA20 연속 3일 우상향 필터 (단순 1일 → 3일, 추세 역전 조기 차단)
        if not (df["MA20"].iloc[-1] > df["MA20"].iloc[-2] > df["MA20"].iloc[-3]):
            funnel["MA20 3일우상향"] = funnel.get("MA20 3일우상향", 0) + 1
            continue

        # 최근 20일 고점 대비 하락률 밴드 (v3: 141건 백테스트 구간 분석 결과 반영)
        # -5~-10.7%(얕은 눌림, 가장 많은 구간)는 WIN율 14.5%로 최저, -10.7~-22.1%는 31~33%로 최고,
        # -22% 이상 급락은 추세붕괴로 0% — drawdown_min/max로 "진짜 눌림목" 구간만 선별
        recent_high = df["고가"].iloc[-20:].max()
        drawdown_from_high = (close - recent_high) / recent_high * 100
        drawdown_min = _cfg["scanner"]["day"]["drawdown_min"]
        drawdown_max = _cfg["scanner"]["day"]["drawdown_max"]
        if not (drawdown_min <= drawdown_from_high <= drawdown_max):
            funnel["고점대비하락밴드"] = funnel.get("고점대비하락밴드", 0) + 1
            continue

        # ④ 거래량 감소 (눌림 3일 vs 직전 20일 비교 — 구간 분리)
        if len(df) < 26:
            continue
        vol_3d   = df["거래량"].iloc[-3:].mean()
        vol_prev = df["거래량"].iloc[-23:-3].mean()
        if vol_prev == 0 or vol_3d >= vol_prev * 0.7:
            funnel["④거래량수축"] = funnel.get("④거래량수축", 0) + 1
            continue
        vol_consec_drop = bool(
            df["거래량"].iloc[-3] > df["거래량"].iloc[-2] > df["거래량"].iloc[-1]
        )

        # ⑤ 수급 필터 (합산 >= supply_min, WIN 평균 3.44 vs LOSS 2.94 기준)
        supply_min = _cfg["scanner"]["day"]["supply_min"]
        flow = get_investor_flow(ticker)
        inst_days = 0
        foreign_days = 0
        if flow is not None:
            inst_days = flow["기관_순매수일"]
            foreign_days = flow["외국인_순매수일"]
            if inst_days + foreign_days < supply_min:
                funnel["⑤수급"] = funnel.get("⑤수급", 0) + 1
                continue

        # RSI 하드 필터: 과매수 구간 제외
        rsi_val = df["RSI"].iloc[-1]
        if rsi_val > 70:
            funnel["RSI>70"] = funnel.get("RSI>70", 0) + 1
            continue

        # RSI 구간 점수
        if 40 <= rsi_val <= 55:
            rsi_score = 10
        elif 30 <= rsi_val < 40:
            rsi_score = 5
        else:
            rsi_score = 0

        atr = df["ATR"].iloc[-1]
        max_loss_pct = _cfg["scanner"]["day"]["max_loss_pct"]
        max_profit_pct = _cfg["scanner"]["day"].get("max_profit_pct")
        tp, sl, rr = _calc_exit_prices(close, atr, DAY_TP_MULT, DAY_SL_MULT, max_loss_pct, max_profit_pct)
        net_profit_pct = round(calc_net_profit(close, tp, 1) / close * 100, 2)

        results.append({
            "ticker": ticker,
            "name": candidates.loc[ticker, "name"],
            "buy_price": int(close),
            "close": int(close),
            "pullback_pct": round(pullback_pct, 2),
            "vol_ratio": round(vol_3d / vol_prev, 2),
            "inst_days": inst_days,
            "foreign_days": foreign_days,
            "take_profit": tp,
            "stop_loss": sl,
            "risk_reward": rr,
            "net_profit_pct": net_profit_pct,
            "rsi_score": rsi_score,
            "vol_consec_drop": vol_consec_drop,
        })

    progress.empty()

    # 탈락 단계별 집계 출력 (Actions 로그에서 0건 원인 파악용)
    print(f"[scan_day] {market} 대상 {len(tickers)}종목, 통과 {len(results)}건, 탈락: {funnel}")

    if not results:
        empty = pd.DataFrame()
        empty.attrs["funnel"] = funnel  # 후보가 없는 이유를 알림에 쓰기 위함
        return empty

    return _select_best3(pd.DataFrame(results))


def scan_swing(end_date: str, market: str = "KOSPI") -> pd.DataFrame:
    """
    스윙 눌림목 스캔 (MA60 기준)
    ① 종가 > MA60 > MA120 (중기 상승 추세)
    ② 최근 5일 중 하락일 >= 3 (눌림 발생)
    ③ 종가가 MA60 ±3% 이내 (지지선 근처)
    ④ 5일 평균 거래량 < 20일 평균 × 0.7 (매도 압력 약화)
    ⑤ 기관 OR 외국인 최근 3일 중 순매수 >= 2일
    """
    df_listing = get_stock_listing(market)
    if df_listing.empty:
        return pd.DataFrame()

    candidates = df_listing[
        (df_listing["market_cap"] >= MIN_MARKET_CAP) &
        (df_listing["거래대금"] >= SWING_MIN_TRADE)
    ].copy()

    if candidates.empty:
        return pd.DataFrame()

    results: list[dict] = []
    progress = st.progress(0, text="스윙 눌림목 스캔 중...")
    tickers = candidates.index.tolist()
    start = _get_date_range(end_date, days=250)  # MA120 확보

    for i, ticker in enumerate(tickers):
        progress.progress((i + 1) / len(tickers), text=f"분석 중: {ticker} ({i+1}/{len(tickers)})")

        df = get_ohlcv(ticker, start, end_date)
        if len(df) < 125:
            continue

        df = add_moving_averages(df)
        df = add_atr(df)
        df = add_rsi(df)
        df = df.dropna(subset=["MA20", "MA60", "MA120", "ATR", "RSI"])

        if len(df) < 7:
            continue

        close = df["종가"].iloc[-1]
        ma60 = df["MA60"].iloc[-1]
        ma120 = df["MA120"].iloc[-1]

        # ① 장기 상승 추세 (MA120 위 유지, MA60 단기 이탈 허용)
        if not (close > ma120 and ma120 > df["MA120"].iloc[-2]):
            continue

        # ② 최근 5일 중 하락일 >= 3
        if _count_down_days(df, window=5) < 3:
            continue

        # ③ MA60 ±band% 이내 (MA60 살짝 아래까지 허용)
        band_pct = _cfg["scanner"]["pullback_band"] * 100
        pullback_pct = (close - ma60) / ma60 * 100
        if not (-band_pct <= pullback_pct <= 1.0):
            continue

        # MA20 연속 3일 우상향 필터 (단기 지지선 + 추세 역전 조기 차단)
        if not (df["MA20"].iloc[-1] > df["MA20"].iloc[-2] > df["MA20"].iloc[-3]):
            continue

        # ④ 거래량 감소 (눌림 5일 vs 직전 20일 비교 — 구간 분리)
        if len(df) < 28:
            continue
        vol_5d   = df["거래량"].iloc[-5:].mean()
        vol_prev = df["거래량"].iloc[-25:-5].mean()
        if vol_prev == 0 or vol_5d >= vol_prev * 0.7:
            continue
        vol_consec_drop = bool(
            df["거래량"].iloc[-3] > df["거래량"].iloc[-2] > df["거래량"].iloc[-1]
        )

        # ⑤ 수급 필터 (합산 >= supply_min)
        supply_min = _cfg["scanner"]["swing"]["supply_min"]
        flow = get_investor_flow(ticker)
        inst_days = 0
        foreign_days = 0
        if flow is not None:
            inst_days = flow["기관_순매수일"]
            foreign_days = flow["외국인_순매수일"]
            if inst_days + foreign_days < supply_min:
                continue

        # RSI 구간 점수
        rsi_val = df["RSI"].iloc[-1]
        if 40 <= rsi_val <= 55:
            rsi_score = 10
        elif 30 <= rsi_val < 40:
            rsi_score = 5
        else:
            rsi_score = 0

        atr = df["ATR"].iloc[-1]
        max_loss_pct = _cfg["scanner"]["swing"]["max_loss_pct"]
        tp, sl, rr = _calc_exit_prices(close, atr, SWING_TP_MULT, SWING_SL_MULT, max_loss_pct)

        results.append({
            "ticker": ticker,
            "name": candidates.loc[ticker, "name"],
            "buy_price": int(close),
            "close": int(close),
            "pullback_pct": round(pullback_pct, 2),
            "vol_ratio": round(vol_5d / vol_prev, 2),
            "inst_days": inst_days,
            "foreign_days": foreign_days,
            "ma60": int(ma60),
            "ma120": int(ma120),
            "take_profit": tp,
            "stop_loss": sl,
            "risk_reward": rr,
            "rsi_score": rsi_score,
            "vol_consec_drop": vol_consec_drop,
        })

    progress.empty()

    if not results:
        return pd.DataFrame()

    return _select_best3(pd.DataFrame(results))
