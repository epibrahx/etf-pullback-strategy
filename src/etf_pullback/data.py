from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import pandas as pd
import requests
import yfinance as yf

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
_EM_AVAILABLE = True


def cn_symbol(code: str) -> str:
    if code.startswith(("5", "6")):
        return f"sh{code}"
    if code.startswith(("4", "8")):
        return f"bj{code}"
    return f"sz{code}"


def _standardize_df(df: pd.DataFrame) -> pd.DataFrame | None:
    if df is None or df.empty:
        return None
    cols = ["date", "open", "high", "low", "close", "volume"]
    out = df[cols].copy()
    for c in ["open", "high", "low", "close", "volume"]:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out = out.dropna().sort_values("date").reset_index(drop=True)
    return out if not out.empty else None


def _fetch_cn_tencent_qfq(code: str, bars: int = 140) -> pd.DataFrame | None:
    sym = cn_symbol(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{bars},qfq"
    r = _SESSION.get(url, timeout=8)
    r.raise_for_status()
    payload = r.json().get("data", {}).get(sym, {})
    rows = payload.get("qfqday") or payload.get("day") or []
    if not rows:
        return None
    # Tencent row order: [date, open, close, high, low, volume, ...]
    parsed = [
        {"date": row[0], "open": row[1], "close": row[2], "high": row[3], "low": row[4], "volume": row[5]}
        for row in rows if len(row) >= 6
    ]
    return _standardize_df(pd.DataFrame(parsed))


def _fetch_cn_sina_kline(code: str, bars: int = 140, scale: int = 240) -> pd.DataFrame | None:
    sym = cn_symbol(code)
    url = (
        "https://quotes.sina.cn/cn/api/json_v2.php/"
        f"CN_MarketDataService.getKLineData?symbol={sym}&scale={scale}&ma=no&datalen={bars}"
    )
    r = _SESSION.get(url, timeout=8)
    r.raise_for_status()
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        return None
    df = pd.DataFrame(rows).rename(columns={"day": "date"})
    return _standardize_df(df)


def _fetch_cn_em_etf(code: str, days: int = 240) -> pd.DataFrame | None:
    global _EM_AVAILABLE
    if not _EM_AVAILABLE:
        return None
    try:
        import akshare as ak
        start = (datetime.now() - timedelta(days=days)).strftime("%Y%m%d")
        df = ak.fund_etf_hist_em(symbol=code, period="daily", start_date=start, adjust="qfq")
        if df is None or df.empty:
            return None
        df = df.rename(columns={
            "日期": "date", "开盘": "open", "最高": "high",
            "最低": "low", "收盘": "close", "成交量": "volume",
        })
        df["date"] = df["date"].astype(str)
        return _standardize_df(df)
    except Exception:
        # shortcut: trip circuit breaker for the run if Eastmoney blocks overseas CI IPs, upgrade to proxy if needed
        _EM_AVAILABLE = False
        return None


def fetch_cn_one(code: str, is_etf: bool = False, bars: int = 140) -> pd.DataFrame | None:
    if is_etf:
        df = _fetch_cn_em_etf(code)
        if df is not None:
            return df.iloc[-bars:].reset_index(drop=True)
    try:
        return _fetch_cn_tencent_qfq(code, bars=bars)
    except Exception:
        try:
            return _fetch_cn_sina_kline(code, bars=bars)
        except Exception:
            return None


def fetch_cn_batch(codes: list[str], etf_codes: set[str] | None = None, bars: int = 140) -> dict[str, pd.DataFrame]:
    etf_set = etf_codes or set()
    unique_codes = list(dict.fromkeys(codes))
    # Probe one ETF first so Eastmoney circuit-breaker trips once rather than 8x in parallel
    for c in unique_codes:
        if c in etf_set:
            first_df = fetch_cn_one(c, is_etf=True, bars=bars)
            results: dict[str, pd.DataFrame] = {c: first_df} if first_df is not None else {}
            remaining = [x for x in unique_codes if x != c]
            break
    else:
        results = {}
        remaining = unique_codes

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(fetch_cn_one, c, c in etf_set, bars): c for c in remaining}
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                df = fut.result()
                if df is not None:
                    results[code] = df
            except Exception:
                continue
    return results


def fetch_cn_30m_batch(codes: list[str], bars: int = 60) -> dict[str, pd.DataFrame]:
    unique = list(dict.fromkeys(codes))
    if not unique:
        return {}
    results: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(_fetch_cn_sina_kline, c, bars, 30): c for c in unique}
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                df = fut.result()
                if df is not None:
                    results[code] = df
            except Exception:
                continue
    return results


def fetch_us_batch(tickers: list[str], period: str = "9mo", interval: str = "1d") -> dict[str, pd.DataFrame]:
    unique = list(dict.fromkeys(tickers))
    if not unique:
        return {}
    raw = yf.download(
        unique, period=period, interval=interval, group_by="ticker",
        auto_adjust=True, progress=False, threads=True,
    )
    results: dict[str, pd.DataFrame] = {}
    if raw is None or raw.empty:
        return results

    is_multi = isinstance(raw.columns, pd.MultiIndex)
    date_fmt = "%Y-%m-%d %H:%M" if interval != "1d" else "%Y-%m-%d"
    for t in unique:
        try:
            sub = raw[t].copy() if is_multi else raw.copy()
            sub = sub.dropna(subset=["Open", "High", "Low", "Close"]).reset_index()
            date_col = "Datetime" if "Datetime" in sub.columns else ("Date" if "Date" in sub.columns else sub.columns[0])
            sub = sub.rename(columns={
                date_col: "date", "Open": "open", "High": "high",
                "Low": "low", "Close": "close", "Volume": "volume",
            })
            sub["date"] = pd.to_datetime(sub["date"]).dt.strftime(date_fmt)
            df = _standardize_df(sub)
            if df is not None:
                results[t] = df
        except Exception:
            continue
    return results


def fetch_us_30m_batch(tickers: list[str], period: str = "1mo") -> dict[str, pd.DataFrame]:
    return fetch_us_batch(tickers, period=period, interval="30m")


def fetch_intraday_series(market: str, code: str, scale: int = 30, bars: int = 320) -> pd.DataFrame | None:
    """Fetch multi-day intraday bars (30m/60m) for single-bar daily drill-down."""
    if scale not in (30, 60) or not code:
        return None
    mkt = market.upper()
    if mkt == "CN":
        try:
            return _fetch_cn_sina_kline(code, bars=bars, scale=scale)
        except Exception:
            return None
    if mkt == "US":
        try:
            return fetch_us_batch([code], period="60d", interval=f"{scale}m").get(code)
        except Exception:
            return None
    return None


def fetch_live_prices(market: str, codes: list[str]) -> dict[str, float]:
    """Fast batch snapshot (~100ms for CN via Tencent qt.gtimg.cn) for real-time mark-to-market PnL."""
    unique = [c for c in dict.fromkeys(codes) if c]
    if not unique:
        return {}
    mkt = market.upper()
    prices: dict[str, float] = {}
    if mkt == "CN":
        try:
            syms = ",".join(cn_symbol(c) for c in unique)
            r = _SESSION.get(f"https://qt.gtimg.cn/q={syms}", timeout=4)
            r.raise_for_status()
            for line in r.text.splitlines():
                parts = line.split("~")
                if len(parts) > 3:
                    code = parts[2].strip()
                    px = float(parts[3])
                    if code and px > 0:
                        prices[code] = px
        except Exception:
            pass
        return prices
    if mkt == "US":
        try:
            raw = yf.download(unique, period="2d", interval="1d", group_by="ticker", progress=False, threads=True)
            if raw is not None and not raw.empty:
                is_multi = isinstance(raw.columns, pd.MultiIndex)
                for t in unique:
                    sub = raw[t] if is_multi else raw
                    closes = sub["Close"].dropna()
                    if not closes.empty:
                        prices[t] = float(closes.iloc[-1])
        except Exception:
            pass
    return prices
