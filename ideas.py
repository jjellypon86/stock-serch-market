"""
아이디어 스크리너 — 사용자 가설(매출은 늘고 차트는 빠진 종목)을 조건으로 옮겨 후보 풀을 만든다.

- 추천이 아니라 '조건을 통과한 목록'이다. 이 조건 조합의 수익성은 아직 검증되지 않았다(과거 재무 데이터 없음).
- 매주 자동 실행(weekly_ideas.yml)으로 후보를 비공개 시트(ideas_growth)에 기록하고, 20·60거래일 뒤
  같은 기간 시장지수 대비 비용 반영 초과수익을 자동 판정해 앞으로의 증거를 쌓는다.
- 시세는 FinanceDataReader, 분기 재무는 네이버 증권 모바일 API(finance/quarter).
"""

from __future__ import annotations

import time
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
    # 아래는 나중에 추가된 컬럼 — 반드시 tag 뒤에만 덧붙여야 기존 행과 _COL 인덱스가 어긋나지 않는다
    "op_margin", "debt_ratio", "roe", "profit_q4", "per", "pbr",
]
_COL = {name: i + 1 for i, name in enumerate(IDEAS_COLUMNS)}

CHECK_DEFAULTS: dict[str, float] = {
    "min_rev_yoy": 30.0, "min_profit_quarters": 4, "max_debt_ratio": 200.0, "min_op_margin": 5.0,
    "soft_fall_min": -35.0, "soft_fall_max": -20.0, "max_vol60": 45.0,
}
CHECK: dict[str, float] = {**CHECK_DEFAULTS, **(P.get("checklist") or {})}  # 키가 없으면 기본값 → 기존 동작 유지


def _to_num(value: object) -> float | None:
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def _clean(value: object, digits: int) -> float | str:
    """시트에 쓸 수 있게 NaN은 빈 칸으로, 숫자는 반올림"""
    number = _to_num(value)
    return "" if number is None or pd.isna(number) else round(number, digits)


def _get_json_retry(url: str, retries: int = 3) -> dict | None:
    """네이버 API 조회: 호출 간 0.2초 지연, 429/5xx는 지수 백오프로 재시도. 실패하면 None (로그에 URL·종목을 출력하지 않음)"""
    for attempt in range(retries):
        time.sleep(0.2)
        try:
            resp = requests.get(url, headers=_NAVER_HEADERS, timeout=10)
        except Exception:
            time.sleep(2 ** attempt)
            continue
        if resp.status_code == 429 or resp.status_code >= 500:
            time.sleep(2 ** attempt)
            continue
        try:
            return resp.json()
        except ValueError:
            return None
    return None


def _parse_finance(data: dict | None) -> tuple[dict[str, dict[str, float | None]], dict[str, bool]]:
    """finance API 응답 → (행 제목별 {기간키: 값}, 기간키별 추정치 여부)"""
    info = (data or {}).get("financeInfo") or {}
    estimated = {t["key"]: t.get("isConsensus") == "Y" for t in info.get("trTitleList", [])}
    rows = {
        r.get("title"): {k: _to_num(v.get("value")) for k, v in (r.get("columns") or {}).items()}
        for r in info.get("rowList", [])
    }
    return rows, estimated


def _fetch_quarter(code: str) -> dict[str, float | str] | None:
    """최근 확정 분기 매출·영업이익, 전년 동기 대비 매출 증가율, 최근 4분기 흑자 분기 수 (확정치만, 추정치 제외)"""
    rows, estimated = _parse_finance(
        _get_json_retry(f"https://m.stock.naver.com/api/stock/{code}/finance/quarter")
    )
    revenue, op = rows.get("매출액", {}), rows.get("영업이익", {})
    actual = sorted(k for k, v in revenue.items() if v is not None and not estimated.get(k, False))
    if not actual:
        return None
    latest = actual[-1]
    base = revenue.get(str(int(latest[:4]) - 1) + latest[4:])
    if not base or base <= 0 or revenue[latest] is None:
        return None
    last4 = actual[-4:]
    profit_q4 = float("nan")
    if len(last4) == 4 and all(op.get(k) is not None for k in last4):
        profit_q4 = float(sum(1 for k in last4 if (op[k] or 0) > 0))
    return {
        "quarter": latest,
        "rev_yoy": (float(revenue[latest]) / base - 1) * 100,
        "op_eok": float(op[latest]) if op.get(latest) is not None else float("nan"),
        "profit_q4": profit_q4,
    }


def _fetch_annual(code: str) -> dict[str, float]:
    """최근 확정 연도의 영업이익률·부채비율·ROE·PER·PBR (없으면 NaN)"""
    rows, estimated = _parse_finance(
        _get_json_retry(f"https://m.stock.naver.com/api/stock/{code}/finance/annual")
    )
    out: dict[str, float] = {}
    for key, title in (("op_margin", "영업이익률"), ("debt_ratio", "부채비율"), ("roe", "ROE"), ("per", "PER"), ("pbr", "PBR")):
        series = rows.get(title, {})
        actual = sorted(k for k, v in series.items() if v is not None and not estimated.get(k, False))
        out[key] = float(series[actual[-1]] or 0.0) if actual else float("nan")
    return out


def enrich_candidates(picked: pd.DataFrame) -> pd.DataFrame:
    """필터를 통과한 후보(≤20개)에만 연간 재무(영업이익률·부채비율·ROE·PER·PBR)를 추가"""
    if picked.empty:
        return picked
    out = picked.copy()
    extras = [_fetch_annual(str(t)) for t in out["ticker"]]
    for col in ("op_margin", "debt_ratio", "roe", "per", "pbr"):
        out[col] = [e.get(col, float("nan")) for e in extras]
    if "financial" in out.columns:
        # 금융업은 예금·보험부채 때문에 부채비율이 구조적으로 높아 비교 대상이 아니므로 비워 둔다(체크에서 제외)
        out.loc[out["financial"], "debt_ratio"] = float("nan")
    return out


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


def _industry_code(code: str) -> int | None:
    """네이버 업종코드 (조회 실패 시 None)"""
    data = _get_json_retry(f"https://m.stock.naver.com/api/stock/{code}/integration") or {}
    number = _to_num(data.get("industryCode"))
    return None if number is None else int(number)


def apply_idea_filter(pool: pd.DataFrame) -> pd.DataFrame:
    """사용자 가설 + 위험 필터를 통과한 후보 (매출 증가율 순 정렬, 평가 순위 아님). 우선주는 제외, 금융주는 별도 한도"""
    if pool.empty:
        return pool
    df = pool.dropna(subset=["rev_yoy", "high52", "vol60"]).copy()
    if bool(P.get("exclude_preferred", True)):
        df = df[df["ticker"].astype(str).str.endswith("0")]
    vol_limit = df["vol60"].quantile(1 - float(P["vol_cut_pct"]) / 100)
    mask = (
        (df["rev_yoy"] >= float(P["min_rev_yoy"]))
        & df["high52"].between(float(P["fall_min"]), float(P["fall_max"]))
        & (df["vol60"] <= vol_limit)
        & (df["max20"] < float(P["max20_cap"]))
    )
    if bool(P["require_profit"]):
        mask &= df["op_eok"] > 0
    ranked = df[mask].sort_values("rev_yoy", ascending=False).reset_index(drop=True)

    # 금융주가 목록을 채우지 않도록 일반 종목과 금융주의 한도를 따로 둔다. 업종 조회는 한도가 찰 때까지만
    codes = {int(c) for c in P.get("financial_industry_codes", [])}
    limit, max_financial = int(P["max_ideas"]), int(P.get("max_financial", 5))
    general: list[int] = []
    financial: list[int] = []
    unknown = 0
    for idx, ticker in ranked["ticker"].items():
        if len(general) >= limit and len(financial) >= max_financial:
            break
        industry = _industry_code(str(ticker))
        if industry is None:
            unknown += 1  # 업종을 확인하지 못하면 부채비율 적용 여부를 알 수 없어 제외
        elif industry in codes:
            if len(financial) < max_financial:
                financial.append(idx)
        elif len(general) < limit:
            general.append(idx)
    print(f"[ideas] 업종 확인: 일반 {len(general)}종목, 금융 {len(financial)}종목, 확인 실패 {unknown}종목 제외")
    out = ranked.loc[sorted(general + financial)].copy()
    out["financial"] = out.index.isin(financial)
    return out.reset_index(drop=True)


def _get_ideas_worksheet():
    creds = Credentials.from_service_account_info(st.secrets["gcp_service_account"], scopes=SCOPES)
    sh = gspread.authorize(creds).open(SHEET_NAME)
    try:
        ws = sh.worksheet(IDEAS_WS)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=IDEAS_WS, rows=1000, cols=len(IDEAS_COLUMNS))
        ws.append_row(IDEAS_COLUMNS)
        return ws

    # 기존 시트는 IDEAS_COLUMNS에 새 컬럼이 추가돼도 헤더가 갱신되지 않으므로 매번 대조해 누락분을 뒤에 보강(멱등)
    try:
        header = ws.row_values(1)
        missing = [c for c in IDEAS_COLUMNS if c not in header]
        if missing:
            needed = len(header) + len(missing)
            if ws.col_count < needed:
                ws.add_cols(needed - ws.col_count)
            ws.update(range_name=gspread.utils.rowcol_to_a1(1, len(header) + 1), values=[missing])
    except Exception:
        pass  # 헤더 보강에 실패해도 기존 데이터 조회/저장은 계속 가능해야 함
    return ws


def save_ideas(df: pd.DataFrame, scan_date: str) -> tuple[bool, str, int, int, int]:
    """
    후보를 비공개 시트에 기록 (scan_date+종목 중복은 건너뜀). 이미 있는 행의 새 컬럼이 비어 있으면 채워 넣는다(보강).
    반환: (성공, 에러, 저장수, 중복수, 보강수)
    """
    if not _is_configured():
        return False, "gcp_service_account secrets 미설정", 0, 0, 0
    try:
        ws = _get_ideas_worksheet()
        existing: dict[tuple[str, str], tuple[int, dict[str, object]]] = {}
        for i, er in enumerate(ws.get_all_records()):
            if str(er.get("tag", "")) != TAG:  # 조건 버전(tag)이 다르면 별도 기록
                continue
            existing[(str(er.get("scan_date", "")), _norm_ticker(er.get("ticker", "")))] = (i + 2, er)

        rows: list[list[object]] = []
        backfill: list[dict[str, object]] = []
        skipped = 0
        a1 = gspread.utils.rowcol_to_a1
        for _, r in df.iterrows():
            ticker = _norm_ticker(r["ticker"])
            key = (scan_date, ticker)
            if key in existing:
                skipped += 1
                row_no, record = existing[key]
                if str(record.get("op_margin", "")).strip() == "" and str(record.get("profit_q4", "")).strip() == "":
                    cells = [
                        _clean(r.get("op_margin"), 1), _clean(r.get("debt_ratio"), 1), _clean(r.get("roe"), 1),
                        _clean(r.get("profit_q4"), 0), _clean(r.get("per"), 1), _clean(r.get("pbr"), 2),
                    ]
                    if any(c != "" for c in cells):
                        backfill.append({
                            "range": f"{a1(row_no, _COL['op_margin'])}:{a1(row_no, _COL['pbr'])}",
                            "values": [cells],
                        })
                continue
            values: dict[str, object] = {
                "scan_date": scan_date, "ticker": "'" + ticker, "name": r["name"], "market": r["market"],
                "close": int(r["close"]), "quarter": str(r["quarter"]),
                "rev_yoy": _clean(r["rev_yoy"], 1), "op_eok": _clean(r["op_eok"], 1),
                "high52": _clean(r["high52"], 1), "vol60": _clean(r["vol60"], 1), "mcap_eok": _clean(r["mcap_eok"], 0),
                "tag": TAG,
                "op_margin": _clean(r.get("op_margin"), 1), "debt_ratio": _clean(r.get("debt_ratio"), 1),
                "roe": _clean(r.get("roe"), 1), "profit_q4": _clean(r.get("profit_q4"), 0),
                "per": _clean(r.get("per"), 1), "pbr": _clean(r.get("pbr"), 2),
            }
            rows.append([values.get(c, "") for c in IDEAS_COLUMNS])
        if rows:
            ws.append_rows(rows, value_input_option="USER_ENTERED")
        if backfill:
            ws.batch_update(backfill, value_input_option="USER_ENTERED")
        return True, "", len(rows), skipped, len(backfill)
    except Exception as e:
        return False, type(e).__name__, 0, 0, 0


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
    return df[df["tag"].astype(str) == TAG]  # 현재 조건 버전만 표시·집계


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


def _opt(value: object) -> float | None:
    number = _to_num(value)
    return None if number is None or pd.isna(number) else number


def checklist_for_row(row: pd.Series | dict[str, object], cfg: dict[str, float] | None = None) -> dict[str, object]:
    """
    후보 한 행의 기준 체크리스트. 점수·가중치 없이 기준선 통과 여부(True/False/None=정보 없음)만 계산한다.
    반환: {"items": [{항목, 기준, 값, 충족}], "met": 충족 수, "total": 확인 가능한 항목 수}
    """
    c = cfg or CHECK
    rev, profit, debt, margin, fall, vol = (
        _opt(row.get(k)) for k in ("rev_yoy", "profit_q4", "debt_ratio", "op_margin", "high52", "vol60")
    )
    items: list[dict[str, object]] = [
        {
            "항목": "매출 성장", "기준": f"전년동기 대비 +{c['min_rev_yoy']:.0f}% 이상",
            "값": None if rev is None else f"{rev:+.0f}%",
            "충족": None if rev is None else rev >= c["min_rev_yoy"],
        },
        {
            "항목": "이익 지속", "기준": f"최근 4분기 중 흑자 {c['min_profit_quarters']:.0f}분기 이상",
            "값": None if profit is None else f"{profit:.0f}/4분기 흑자",
            "충족": None if profit is None else profit >= c["min_profit_quarters"],
        },
        {
            "항목": "재무 건전성", "기준": f"부채비율 {c['max_debt_ratio']:.0f}% 이하",
            "값": None if debt is None else f"{debt:.0f}%",
            "충족": None if debt is None else debt <= c["max_debt_ratio"],
        },
        {
            "항목": "수익성", "기준": f"영업이익률 {c['min_op_margin']:.0f}% 이상",
            "값": None if margin is None else f"{margin:.1f}%",
            "충족": None if margin is None else margin >= c["min_op_margin"],
        },
        {
            "항목": "주가 위치", "기준": f"52주 고점 대비 {c['soft_fall_min']:.0f}% ~ {c['soft_fall_max']:.0f}% (완만하게 빠진 쪽)",
            "값": None if fall is None else f"{fall:.0f}%",
            "충족": None if fall is None else c["soft_fall_min"] <= fall <= c["soft_fall_max"],
        },
        {
            "항목": "변동성", "기준": f"60일 연변동성 {c['max_vol60']:.0f}% 이하",
            "값": None if vol is None else f"{vol:.0f}%",
            "충족": None if vol is None else vol <= c["max_vol60"],
        },
    ]
    known = [i for i in items if i["충족"] is not None]
    return {"items": items, "met": sum(1 for i in known if i["충족"]), "total": len(known)}


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_company_card(code: str) -> dict[str, str]:
    """상세 카드용: 회사 소개와 배당수익률. 보기 시점에 한 종목만 조회하고 시트에는 저장하지 않는다."""
    out = {"summary": "", "dividend": ""}
    annual = _get_json_retry(f"https://m.stock.naver.com/api/stock/{code}/finance/annual") or {}
    summary = annual.get("corporationSummary") or {}
    out["summary"] = " ".join(str(summary[k]).strip() for k in ("comment1", "comment2", "comment3") if summary.get(k))
    integration = _get_json_retry(f"https://m.stock.naver.com/api/stock/{code}/integration") or {}
    for item in integration.get("totalInfos", []):
        if item.get("code") == "dividendYieldRatio":
            out["dividend"] = str(item.get("value", ""))
    return out


def summarize_by_checklist(df: pd.DataFrame) -> list[dict[str, object]]:
    """
    체크리스트 충족 수(5개 이상 vs 미만)별 20·60거래일 성적. 새 지표가 없는 과거 행(확인 가능 항목 4개 미만)은 제외한다.
    표본이 작으면 의미가 없으므로 판정 수를 함께 보여 준다.
    """
    if df.empty:
        return []
    d = df.copy()
    checks = [checklist_for_row(r) for _, r in d.iterrows()]
    d["_met"] = [int(c["met"]) for c in checks]
    d["_total"] = [int(c["total"]) for c in checks]
    d = d[d["_total"] >= 4]
    out: list[dict[str, object]] = []
    for label, mask in (("5개 이상 충족", d["_met"] >= 5), ("5개 미만 충족", d["_met"] < 5)):
        row: dict[str, object] = {"구분": label}
        for hold in HOLDS:
            col = f"d{hold}_net_excess"
            vals = pd.to_numeric(d.loc[mask, col], errors="coerce").dropna() if col in d.columns else pd.Series(dtype=float)
            row[f"{hold}일 판정 수"] = len(vals)
            row[f"{hold}일 평균 초과(%)"] = round(float(vals.mean()), 2) if len(vals) else "–"
        out.append(row)
    return out
