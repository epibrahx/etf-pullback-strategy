from dataclasses import dataclass
import pandas as pd


@dataclass(frozen=True)
class PositionPlan:
    entry_price: float
    local_low: float
    stop_price: float
    stop_pct: float
    breakeven_price: float  # 1R target to move stop to breakeven
    shares: int
    amount: float
    weight_pct: float
    valid: bool
    note: str


@dataclass(frozen=True)
class Intraday30mSignal:
    ready: bool
    close: float
    ma20: float
    local_low: float
    vol_ratio: float
    stop_pct: float
    note: str


@dataclass(frozen=True)
class StockSignal:
    code: str
    name: str
    etf_code: str
    etf_name: str
    signal_type: str  # "PULLBACK_BUY" | "SPRING_BUY" | "WATCH_NEAR_SUPPORT"
    close: float
    ma20: float
    ma60: float
    ret_20d: float
    ret_60d: float
    rs_vs_etf_20d: float
    vol_shrink_ratio: float
    support_level: float
    position: PositionPlan
    m30: Intraday30mSignal | None = None


@dataclass(frozen=True)
class SectorEval:
    code: str
    name: str
    close: float
    ma20: float
    ma60: float
    ret_20d: float
    ret_60d: float
    momentum_score: float
    is_stage2: bool
    breadth_ratio: float
    qualified: bool


def calculate_position(
    entry_price: float,
    local_low: float,
    capital: float = 500_000.0,
    risk_per_trade: float = 0.01,
    max_pos_pct: float = 0.20,
    stop_buffer: float = 0.015,
    max_stop_pct: float = 0.07,
    lot_size: int = 100,
) -> PositionPlan:
    """Turtle risk-parity sizing: cap loss at 1.0% of equity, 20% stock black-swan cap, reject stops > 7%."""
    stop_price = local_low * (1.0 - stop_buffer)
    stop_pct = (entry_price - stop_price) / entry_price if entry_price > 0 else 0.0
    breakeven_price = entry_price * (1.0 + max(stop_pct, 0.0))

    if stop_pct <= 0:
        return PositionPlan(entry_price, local_low, stop_price, stop_pct, breakeven_price, 0, 0.0, 0.0, False, "止损价异常")
    if stop_pct > max_stop_pct:
        return PositionPlan(
            entry_price, local_low, stop_price, stop_pct, breakeven_price, 0, 0.0, 0.0, False,
            f"距最低点止损宽 {stop_pct:.1%} > {max_stop_pct:.0%} 上限，放弃追高",
        )

    raw_amount = (capital * risk_per_trade) / stop_pct
    target_amount = min(raw_amount, capital * max_pos_pct)
    lots = int(target_amount // (entry_price * lot_size))
    shares = lots * lot_size
    actual_amount = shares * entry_price
    weight_pct = actual_amount / capital if capital > 0 else 0.0
    note = f"按{max_pos_pct:.0%}个股安全阀封顶" if raw_amount > capital * max_pos_pct else f"标准{risk_per_trade:.1%}本金风险定仓"
    return PositionPlan(
        entry_price=entry_price,
        local_low=local_low,
        stop_price=stop_price,
        stop_pct=stop_pct,
        breakeven_price=breakeven_price,
        shares=shares,
        amount=actual_amount,
        weight_pct=weight_pct,
        valid=shares > 0,
        note=note if shares > 0 else "资金不足一手",
    )


def evaluate_etf(
    code: str,
    name: str,
    df: pd.DataFrame,
    holding_dfs: dict[str, pd.DataFrame],
    min_breadth: float = 0.60,
) -> SectorEval | None:
    if df is None or len(df) < 65:
        return None

    close = df["close"]
    vol = df["volume"]
    c_now = float(close.iloc[-1])
    ma20 = float(close.iloc[-20:].mean())
    ma60 = float(close.iloc[-60:].mean())
    ma60_prev5 = float(close.iloc[-65:-5].mean())

    ret_20d = float(c_now / close.iloc[-21] - 1.0)
    ret_60d = float(c_now / close.iloc[-61] - 1.0)
    momentum_score = 0.5 * ret_20d + 0.5 * ret_60d

    # Weinstein Stage 2: above rising/flat MA60 with positive absolute momentum,
    # OR fresh high-volume box breakout above MA60.
    ma60_rising = ma60 >= ma60_prev5 * 0.998
    vol_ma20 = float(vol.iloc[-21:-1].mean()) if len(vol) > 21 else float(vol.mean())
    box_high_20 = float(close.iloc[-21:-1].max())
    fresh_breakout = c_now > ma60 and c_now >= box_high_20 and float(vol.iloc[-1]) >= 1.5 * vol_ma20
    is_stage2 = (c_now > ma60 and ma60_rising and ret_20d > 0) or fresh_breakout

    # Breadth check: >= 60% of core holdings above MA60 (or MA20 if <60 bars)
    valid_holdings = 0
    bullish_holdings = 0
    for h_df in holding_dfs.values():
        if h_df is None or len(h_df) < 25:
            continue
        valid_holdings += 1
        hc = float(h_df["close"].iloc[-1])
        hma60 = float(h_df["close"].iloc[-60:].mean()) if len(h_df) >= 60 else float(h_df["close"].mean())
        hma20 = float(h_df["close"].iloc[-20:].mean())
        if hc > hma60 or hc > hma20:
            bullish_holdings += 1

    breadth_ratio = (bullish_holdings / valid_holdings) if valid_holdings > 0 else 0.0
    qualified = is_stage2 and breadth_ratio >= min_breadth

    return SectorEval(
        code=code,
        name=name,
        close=c_now,
        ma20=ma20,
        ma60=ma60,
        ret_20d=ret_20d,
        ret_60d=ret_60d,
        momentum_score=momentum_score,
        is_stage2=is_stage2,
        breadth_ratio=breadth_ratio,
        qualified=qualified,
    )


def select_top_sectors(evals: list[SectorEval], top_n: int = 4) -> list[SectorEval]:
    qualified = [e for e in evals if e.qualified]
    qualified.sort(key=lambda x: x.momentum_score, reverse=True)
    return qualified[:top_n]


def _has_excessive_upper_wicks(df: pd.DataFrame) -> bool:
    """Filter out choppy 'door-drawing' stocks (>=4 shooting-star bars with >6% range and >65% upper wick in 20d)."""
    recent = df.iloc[-20:]
    body_top = recent[["open", "close"]].max(axis=1)
    full_range = (recent["high"] - recent["low"]).clip(lower=1e-6)
    upper_wick_share = (recent["high"] - body_top) / full_range
    amp = full_range / recent["low"].clip(lower=1e-6)
    ugly = (upper_wick_share > 0.65) & (amp > 0.06)
    return int(ugly.sum()) >= 4


def evaluate_stock_in_sector(
    code: str,
    name: str,
    df: pd.DataFrame,
    sector: SectorEval,
    capital: float = 500_000.0,
    lot_size: int = 100,
) -> StockSignal | None:
    if df is None or len(df) < 65:
        return None
    if _has_excessive_upper_wicks(df):
        return None

    close = df["close"]
    open_ = df["open"]
    high = df["high"]
    low = df["low"]
    vol = df["volume"]

    c_now = float(close.iloc[-1])
    o_now = float(open_.iloc[-1])
    c_prev = float(close.iloc[-2])
    o_prev = float(open_.iloc[-2])
    h_prev = float(high.iloc[-2])

    ma20 = float(close.iloc[-20:].mean())
    ma60 = float(close.iloc[-60:].mean())
    ret_20d = float(c_now / close.iloc[-21] - 1.0)
    ret_60d = float(c_now / close.iloc[-61] - 1.0)
    rs_20d = ret_20d - sector.ret_20d

    # O'Neil RS filter: must outperform ETF on 20d or 60d, and never lag ETF by >2% on 20d
    is_leader = (ret_20d >= sector.ret_20d - 0.02) and (ret_20d >= sector.ret_20d or ret_60d >= sector.ret_60d)
    if not is_leader:
        return None

    max_vol_20d = float(vol.iloc[-20:].max())
    min_vol_3d = float(vol.iloc[-3:].min())
    vol_ma20 = float(vol.iloc[-20:].mean())
    vol_shrink_ratio = (min_vol_3d / max_vol_20d) if max_vol_20d > 0 else 1.0

    # Bullish reversal candle today (right-side confirmation)
    is_bull_candle = (c_now > o_now) and (c_now > c_prev)
    prev_body_top = max(o_prev, c_prev)
    right_side_confirm = is_bull_candle and (c_now > h_prev or c_now > prev_body_top)

    # --- Signal B: Wyckoff Spring (pierce or test 25-day box low, reclaim on right side) ---
    prior_box_low = float(low.iloc[-30:-3].min())
    recent_2d_low = float(low.iloc[-2:].min())
    spring_pierced = (prior_box_low * 0.965) <= recent_2d_low <= (prior_box_low * 1.008)
    if c_now >= ma60 * 0.96 and spring_pierced and c_now > prior_box_low and is_bull_candle:
        pos = calculate_position(c_now, recent_2d_low, capital=capital, lot_size=lot_size)
        if pos.valid:
            return StockSignal(
                code=code, name=name, etf_code=sector.code, etf_name=sector.name,
                signal_type="SPRING_BUY", close=c_now, ma20=ma20, ma60=ma60,
                ret_20d=ret_20d, ret_60d=ret_60d, rs_vs_etf_20d=rs_20d,
                vol_shrink_ratio=vol_shrink_ratio, support_level=prior_box_low, position=pos,
            )

    # --- Signal A: Stage-2 Pullback to MA20 / higher-low support + volume dry-up + bull reversal ---
    high_20d = float(high.iloc[-20:].max())
    recent_3d_low = float(low.iloc[-3:].min())
    had_impulse = high_20d >= ma20 * 1.04
    touched_ma20_zone = (ma20 * 0.965) <= recent_3d_low <= (ma20 * 1.025) and c_now <= (ma20 * 1.055)
    vol_dried_up = vol_shrink_ratio <= 0.55

    if c_now > ma60 and had_impulse and touched_ma20_zone and vol_dried_up and right_side_confirm:
        pos = calculate_position(c_now, recent_3d_low, capital=capital, lot_size=lot_size)
        if pos.valid:
            return StockSignal(
                code=code, name=name, etf_code=sector.code, etf_name=sector.name,
                signal_type="PULLBACK_BUY", close=c_now, ma20=ma20, ma60=ma60,
                ret_20d=ret_20d, ret_60d=ret_60d, rs_vs_etf_20d=rs_20d,
                vol_shrink_ratio=vol_shrink_ratio, support_level=ma20, position=pos,
            )

    # --- Watchlist: Leader approaching MA20 or prior box low on shrinking volume (awaiting right-side candle) ---
    near_ma20 = abs(c_now - ma20) / ma20 <= 0.035
    near_box_low = abs(c_now - prior_box_low) / prior_box_low <= 0.035
    if c_now > ma60 and (near_ma20 or near_box_low) and float(vol.iloc[-1]) <= vol_ma20:
        ref_support = ma20 if near_ma20 else prior_box_low
        ref_low = min(recent_3d_low, ref_support)
        pos = calculate_position(c_now, ref_low, capital=capital, lot_size=lot_size)
        return StockSignal(
            code=code, name=name, etf_code=sector.code, etf_name=sector.name,
            signal_type="WATCH_NEAR_SUPPORT", close=c_now, ma20=ma20, ma60=ma60,
            ret_20d=ret_20d, ret_60d=ret_60d, rs_vs_etf_20d=rs_20d,
            vol_shrink_ratio=vol_shrink_ratio, support_level=ref_support, position=pos,
        )

    return None


def evaluate_30m_trigger(df_30m: pd.DataFrame | None, stop_buffer: float = 0.015) -> Intraday30mSignal | None:
    """Confirm 30-minute right-side strength above 30m MA20 near daily support."""
    if df_30m is None or len(df_30m) < 22:
        return None
    close = df_30m["close"]
    open_ = df_30m["open"]
    low = df_30m["low"]
    vol = df_30m["volume"]

    c_now = float(close.iloc[-1])
    o_now = float(open_.iloc[-1])
    c_prev = float(close.iloc[-2])
    ma20 = float(close.iloc[-20:].mean())
    local_low = float(low.iloc[-6:].min())
    vol_ma10 = float(vol.iloc[-11:-1].mean())
    vol_ratio = (float(vol.iloc[-1]) / vol_ma10) if vol_ma10 > 0 else 1.0

    stop_price = local_low * (1.0 - stop_buffer)
    stop_pct = max(0.0, (c_now - stop_price) / c_now) if c_now > 0 else 0.0

    ready = (c_now > o_now) and (c_now > c_prev) and (c_now > ma20) and (vol_ratio >= 0.90)
    if ready:
        note = f"30m站上MA20 ({vol_ratio:.1f}x量 · 窄损{stop_pct:.1%})"
    elif c_now > ma20:
        note = f"30m MA20上方整固 ({vol_ratio:.1f}x量)"
    else:
        note = f"30m MA20下方蓄势 ({(c_now / ma20 - 1):+.1%})"

    return Intraday30mSignal(
        ready=ready,
        close=c_now,
        ma20=ma20,
        local_low=local_low,
        vol_ratio=vol_ratio,
        stop_pct=stop_pct,
        note=note,
    )


def check_intraday_climax(
    daily_df: pd.DataFrame | None,
    intraday_df: pd.DataFrame | None,
    bars_per_day: int = 8,
    corr_days: int = 10,
    corr_min: float = 0.65,
    z_min: float = 2.0,
    vr_min: float = 2.8,
    uwick_min: float = 0.30,
) -> tuple[float, float, float, float] | None:
    """Detect intraday climax exit when daily close tracks MA20 and 30m/60m spikes >=+2σ on >=2.8x slot volume with stall."""
    if daily_df is None or len(daily_df) < 30 or intraday_df is None:
        return None
    dc = daily_df["close"].astype(float)
    dma20 = dc.rolling(20).mean()
    sub_c, sub_m = dc.iloc[-corr_days:], dma20.iloc[-corr_days:]
    if not sub_m.notna().all():
        return None
    corr = float(sub_c.corr(sub_m))
    if corr < corr_min or float(sub_m.iloc[-1]) <= float(sub_m.iloc[0]) or int((sub_c.iloc[-3:] > sub_m.iloc[-3:]).sum()) < 3:
        return None

    need = max(25, bars_per_day * 5)
    if len(intraday_df) < need:
        return None
    c = intraday_df["close"].astype(float)
    o = intraday_df["open"].astype(float)
    h = intraday_df["high"].astype(float)
    l = intraday_df["low"].astype(float)
    v = intraday_df["volume"].astype(float)

    ma20 = float(c.iloc[-20:].mean())
    std20 = float(c.iloc[-20:].std(ddof=1))
    if std20 <= 1e-8:
        return None
    c_now, o_now, h_now, l_now, v_now = float(c.iloc[-1]), float(o.iloc[-1]), float(h.iloc[-1]), float(l.iloc[-1]), float(v.iloc[-1])
    z = (c_now - ma20) / std20
    if z < z_min:
        return None

    slot_vols = [float(v.iloc[-1 - k * bars_per_day]) for k in range(1, 11) if len(v) > 1 + k * bars_per_day]
    if len(slot_vols) < 3:
        return None
    slot_vma = sum(slot_vols) / len(slot_vols)
    if slot_vma <= 0:
        return None
    vr = v_now / slot_vma
    if vr < vr_min:
        return None

    rng = max(h_now - l_now, 1e-6)
    uwick = (h_now - max(o_now, c_now)) / rng
    if uwick < uwick_min and c_now >= o_now:
        return None
    return (c_now, z, vr, uwick)
