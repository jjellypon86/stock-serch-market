"""
아이디어 스크리너 — 사용자 가설(매출은 늘고 차트는 빠진 종목)을 조건으로 옮겨 후보 풀을 만든다.

- 추천이 아니라 '조건을 통과한 목록'이다. 이 조건 조합의 수익성은 아직 검증되지 않았다(과거 재무 데이터 없음).
- 매주 자동 실행(weekly_ideas.yml)으로 후보를 비공개 시트(ideas_growth)에 기록하고, 20·60거래일 뒤
  같은 기간 시장지수 대비 비용 반영 초과수익을 자동 판정해 앞으로의 증거를 쌓는다.
- 시세는 FinanceDataReader, 분기 재무는 네이버 증권 모바일 API(finance/quarter).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import FinanceDataReader as fdr
import numpy as np
import pandas as pd
import requests
import streamlit as st
import yaml

from paper import COST_PCT, INDEX_CODE, SLIPPAGE, _norm_ticker
from sheets import SCOPES, SHEET_NAME, _is_configured
from utils import _NAVER_HEADERS, get_ohlcv, get_stock_listing

try:
    import gspread
    from google.oauth2.service_account import Credentials
except ImportError:  # sheets._is_configured()가 False를 반환하므로 이후 시트 접근은 일어나지 않음
    gspread = None  # type: ignore[assignment]
    Credentials = None  # type: ignore[assignment,misc]

with open("config.yaml") as _f:
    _cfg = yaml.safe_load(_f)

P = _cfg["ideas"]
TAG: str = str(P["tag"])
HOLDS: list[int] = [20, 60]
LOOKBACK_DAYS = 420
MIN_AGE_DAYS = 27  # 20거래일은 달력으로 최소 27일 이상 걸리므로 그보다 어린 행은 판정 시도하지 않음

IDEAS_WS = "ideas_growth"
IDEAS_COLUMNS = [
    "scan_date", "ticker", "name", "market", "close", "quarter", "rev_yoy", "op_eok",
    "high52", "vol60", "mcap_eok",
    "entry_date", "entry_price",
    "d20_exit_date", "d20_ret", "d20_bench", "d20_net_excess",
    "d60_exit_date", "d60_ret", "d60_bench", "d60_net_excess",
    "tag",
]
_COL = {name: i + 1 for i, name in enumerate(IDEAS_COLUMNS)}


def _to_num(value: object) -> float | None:
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def _clean(value: object, digits: int) -> float | str:
    """시트에 쓸 수 있게 NaN은 빈 칸으로, 숫자는 반올림"""
    number = _to_num(value)
    return "" if number is None or pd.isna(number) else round(number, digits)


def _fetch_quarter(code: str) -> dict[str, float | str] | None:
    """최근 확정 분기 매출·영업이익과 전년 동기 대비 매출 증가율 (확정치만, 추정치 제외)"""
    try:
        resp = requests.get(
            f"https://m.stock.naver.com/api/stock/{code}/finance/quarter", headers=_NAVER_HEADERS, timeout=10
        )
        info = resp.json().get("financeInfo") or {}
    except Exception:
        return None
    estimated = {t["key"]: t.get("isConsensus") == "Y" for t in info.get("trTitleList", [])}
    rows = {
        r.get("title"): {k: _to_num(v.get("value")) for k, v in (r.get("columns") or {}).items()}
        for r in info.get("rowList", [])
    }
    revenue, op = rows.get("매출액", {}), rows.get("영업이익", {})
    actual = sorted(k for k, v in revenue.items() if v is not None and not estimated.get(k, False))
    if not actual:
        return None
    latest = actual[-1]
    base = revenue.get(str(int(latest[:4]) - 1) + latest[4:])
    if not base or base <= 0 or revenue[latest] is None:
        return None
    return {
        "quarter": latest,
        "rev_yoy": (float(revenue[latest]) / base - 1) * 100,
        "op_eok": float(op[latest]) if op.get(latest) is not None else float("nan"),
    }


def _price_metrics(df: pd.DataFrame) -> dict[str, float] | None:
    if len(df) < 260:
        return None
    close, high, vol = df["종가"], df["고가"], df["거래량"]
    last = float(close.iloc[-1])
    if last <= 0:
        return None
    ret = close.pct_change()
    return {
        "close": last,
        "high52": (last / float(high.iloc[-250:].max()) - 1) * 100,
        "vol60": float(ret.iloc[-60:].std() * np.sqrt(252) * 100),
        "max20": float(ret.iloc[-20:].max() * 100),
        "dollar_vol_eok": float((close * vol).iloc[-20:].mean() / 1e8),
    }


def build_idea_pool(date: str) -> pd.DataFrame:
    """거래 가능 종목 전체의 시세 지표 + 최근 분기 재무를 모은 후보 풀 (필터 적용 전)"""
    start = (datetime.strptime(date, "%Y%m%d") - timedelta(days=LOOKBACK_DAYS)).strftime("%Y%m%d")
    base: list[dict[str, object]] = []
    for market in ["KOSPI", "KOSDAQ"]:
        listing = get_stock_listing(market)
        if listing.empty:
            continue
        pool = listing[
            (listing["market_cap"] >= int(P["min_market_cap"])) & (listing["거래대금"] >= int(P["min_trade_value"]))
        ]
        for ticker in pool.index.tolist():
            metrics = _price_metrics(get_ohlcv(ticker, start, date))
            if metrics is None:
                continue
            base.append({
                "ticker": ticker, "name": pool.loc[ticker, "name"], "market": market,
                "mcap_eok": float(pool.loc[ticker, "market_cap"]) / 1e8, **metrics,
            })
    if not base:
        return pd.DataFrame()

    with ThreadPoolExecutor(max_workers=8) as executor:
        finance = list(executor.map(lambda r: _fetch_quarter(str(r["ticker"])), base))
    rows = [{**b, **f} for b, f in zip(base, finance) if f is not None]
    return pd.DataFrame(rows)


def apply_idea_filter(pool: pd.DataFrame) -> pd.DataFrame:
    """사용자 가설 + 위험 필터를 통과한 후보 (매출 증가율 순 정렬, 평가 순위 아님)"""
    if pool.empty:
        return pool
    df = pool.dropna(subset=["rev_yoy", "high52", "vol60"]).copy()
    vol_limit = df["vol60"].quantile(1 - float(P["vol_cut_pct"]) / 100)
    mask = (
        (df["rev_yoy"] >= float(P["min_rev_yoy"]))
        & df["high52"].between(float(P["fall_min"]), float(P["fall_max"]))
        & (df["vol60"] <= vol_limit)
        & (df["max20"] < float(P["max20_cap"]))
    )
    if bool(P["require_profit"]):
        mask &= df["op_eok"] > 0
    return df[mask].sort_values("rev_yoy", ascending=False).head(int(P["max_ideas"])).reset_index(drop=True)


def _get_ideas_worksheet():
    creds = Credentials.from_service_account_info(st.secrets["gcp_service_account"], scopes=SCOPES)
    sh = gspread.authorize(creds).open(SHEET_NAME)
    try:
        return sh.worksheet(IDEAS_WS)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=IDEAS_WS, rows=1000, cols=len(IDEAS_COLUMNS))
        ws.append_row(IDEAS_COLUMNS)
        return ws


def save_ideas(df: pd.DataFrame, scan_date: str) -> tuple[bool, str, int, int]:
    """후보를 비공개 시트에 기록 (scan_date+종목 중복은 건너뜀). 반환: (성공, 에러, 저장수, 중복수)"""
    if not _is_configured():
        return False, "gcp_service_account secrets 미설정", 0, 0
    try:
        ws = _get_ideas_worksheet()
        existing = {
            (str(r.get("scan_date", "")), _norm_ticker(r.get("ticker", ""))) for r in ws.get_all_records()
        }
        rows: list[list[object]] = []
        skipped = 0
        for _, r in df.iterrows():
            ticker = _norm_ticker(r["ticker"])
            if (scan_date, ticker) in existing:
                skipped += 1
                continue
            rows.append([
                scan_date, "'" + ticker, r["name"], r["market"], int(r["close"]), str(r["quarter"]),
                _clean(r["rev_yoy"], 1), _clean(r["op_eok"], 1),
                _clean(r["high52"], 1), _clean(r["vol60"], 1), _clean(r["mcap_eok"], 0),
                *([""] * 10), TAG,
            ])
        if rows:
            ws.append_rows(rows, value_input_option="USER_ENTERED")
        return True, "", len(rows), skipped
    except Exception as e:
        return False, str(e), 0, 0


def _evaluate(ticker: str, market: str, scan_date: str) -> dict[str, object] | None:
    """신호 후 20/60거래일이 지난 만큼 결과 계산 (다음날 시가 매수 → N거래일째 종가, 시장지수 대비, 비용 반영)"""
    signal_day = datetime.strptime(scan_date, "%Y%m%d")
    start = (signal_day - timedelta(days=5)).strftime("%Y-%m-%d")
    end = (signal_day + timedelta(days=max(HOLDS) * 2 + 20)).strftime("%Y-%m-%d")
    df = fdr.DataReader(ticker, start, end)
    if df.empty:
        return None
    labels = list(df.index.strftime("%Y%m%d"))
    if scan_date not in labels:
        return None
    pos = labels.index(scan_date)
    if len(df) <= pos + 1 or float(df["Open"].iloc[pos + 1]) <= 0:
        return None
    bench = fdr.DataReader(INDEX_CODE.get(market, "KS11"), start, end)
    entry_ts = df.index[pos + 1]
    entry_open = float(df["Open"].iloc[pos + 1])
    if entry_ts not in bench.index:
        return None
    b_open = float(bench.loc[entry_ts, "Open"]) or float(bench.loc[entry_ts, "Close"])

    out: dict[str, object] = {"entry_date": entry_ts.strftime("%Y%m%d"), "entry_price": round(entry_open * (1 + SLIPPAGE))}
    for hold in HOLDS:
        if len(df) <= pos + hold:
            continue
        exit_ts = df.index[pos + hold]
        if exit_ts not in bench.index:
            continue
        ret = (float(df["Close"].iloc[pos + hold]) / entry_open - 1) * 100
        b_ret = (float(bench.loc[exit_ts, "Close"]) / b_open - 1) * 100
        out[f"d{hold}"] = [exit_ts.strftime("%Y%m%d"), round(ret, 2), round(b_ret, 2), round(ret - b_ret - COST_PCT, 2)]
    return out


def update_ideas_results() -> tuple[int, str]:
    """20/60거래일이 지난 후보의 결과를 시트에 기록(쓰기 한도를 피하려고 한 번에 배치). 반환: (갱신 행 수, 에러)"""
    if not _is_configured():
        return 0, ""
    try:
        ws = _get_ideas_worksheet()
        today = datetime.now()
        batch: list[dict[str, object]] = []
        updated = 0
        for i, row in enumerate(ws.get_all_records()):
            scan_date = str(row.get("scan_date", "")).strip()
            if not scan_date or (today - datetime.strptime(scan_date, "%Y%m%d")).days < MIN_AGE_DAYS:
                continue
            need = [h for h in HOLDS if str(row.get(f"d{h}_exit_date", "")).strip() == ""]
            if not need:
                continue
            result = _evaluate(_norm_ticker(row.get("ticker", "")), str(row.get("market", "KOSPI")), scan_date)
            if result is None:
                continue
            sheet_row = i + 2
            a1 = gspread.utils.rowcol_to_a1
            batch.append({
                "range": f"{a1(sheet_row, _COL['entry_date'])}:{a1(sheet_row, _COL['entry_price'])}",
                "values": [[result["entry_date"], result["entry_price"]]],
            })
            wrote = False
            for hold in need:
                cells = result.get(f"d{hold}")
                if cells is None:
                    continue
                batch.append({
                    "range": f"{a1(sheet_row, _COL[f'd{hold}_exit_date'])}:{a1(sheet_row, _COL[f'd{hold}_net_excess'])}",
                    "values": [cells],
                })
                wrote = True
            updated += int(wrote)
        for start in range(0, len(batch), 100):
            ws.batch_update(batch[start:start + 100], value_input_option="USER_ENTERED")
        return updated, ""
    except Exception as e:
        return 0, str(e)


@st.cache_data(ttl=300)
def load_ideas_history() -> pd.DataFrame:
    if not _is_configured():
        return pd.DataFrame()
    try:
        records = _get_ideas_worksheet().get_all_records()
    except Exception:
        return pd.DataFrame()
    if not records:
        return pd.DataFrame(columns=IDEAS_COLUMNS)
    df = pd.DataFrame(records)
    df["ticker"] = df["ticker"].map(_norm_ticker)
    return df


def summarize_ideas(df: pd.DataFrame) -> list[dict[str, object]]:
    """보유 기간별 성적 요약. t값은 28일 블록 5개 이상일 때만 계산 (같은 시기 후보는 한 덩어리로 취급)"""
    out: list[dict[str, object]] = []
    for hold in HOLDS:
        col = f"d{hold}_net_excess"
        if df.empty or col not in df.columns:
            continue
        d = df.copy()
        d[col] = pd.to_numeric(d[col], errors="coerce")
        done = d.dropna(subset=[col])
        if done.empty:
            out.append({"보유(거래일)": hold, "판정 완료": 0})
            continue
        ordinal = pd.to_datetime(done["scan_date"].astype(str), format="%Y%m%d").map(pd.Timestamp.toordinal)
        blocks = done[col].groupby(ordinal // 28).mean()
        t_value = float("nan")
        if len(blocks) >= 5 and blocks.std(ddof=1) > 0:
            t_value = float(blocks.mean() / (blocks.std(ddof=1) / np.sqrt(len(blocks))))
        out.append({
            "보유(거래일)": hold,
            "판정 완료": len(done),
            "비용후 시장대비 초과 평균(%)": round(float(done[col].mean()), 2),
            "초과 플러스 비율(%)": round(float((done[col] > 0).mean() * 100), 1),
            "t값(28일 블록)": round(t_value, 2),
        })
    return out
