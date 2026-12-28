"""Martin Luk playbook, translated into pure, testable scanner functions.

Source: the user's summary of Martin Luk's TraderLion / The Trader Podcast
interview. This module implements the *systematic* parts of that playbook:

- Read the market through leaders, not the index (watchlist decay).
- Classify a watchlist as Leading / Mediocre / Lagging off the 50/150 EMA.
- Prefer pullback entries (~80% of his trades) at a rising 9/21 EMA,
  anchored VWAP, prior swing high or gap level, confirmed by an
  undercut-and-reclaim or a bullish reversal candle.
- Mirror image for shorts: broken name rallying into falling resistance.
- Parabolic-short and fake-out (UTAD) detection for climax tops.
- Sell into strength / cover into weakness instead of waiting for a
  deep EMA break.
- Small, formula-driven risk: ~0.3% of equity per trade, ~22% position
  cap, exposure that scales slower than the account.

Deliberately NOT implemented (discretionary or intraday in the source):
1-minute anchored-VWAP triggers, live short execution/borrow checks, and
any wiring into the autonomous decision ledger. Signals here are scanner
output for review, not orders. Nothing in this module is financial advice.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd


@dataclass(frozen=True)
class LukConfig:
    risk_per_trade: float = 0.003       # ~0.3% of equity, his normal size
    max_pos_pct: float = 0.22           # typical position cap 21-22%
    max_stop_pct: float = 0.07          # reject entries whose stop is wider
    min_dollar_volume: float = 0.0      # e.g. 100_000_000 for US names
    support_tolerance: float = 0.02     # how close a pullback must come
    parabolic_extension_adr: float = 8.0  # distance above EMA9, in ADRs


@dataclass(frozen=True)
class LukPosition:
    entry_price: float
    stop_price: float
    stop_pct: float
    shares: int
    amount: float
    weight_pct: float
    valid: bool
    note: str


@dataclass(frozen=True)
class LukSignal:
    signal_type: str   # ML_PULLBACK_LONG | ML_RALLY_SHORT |
                       # ML_PARABOLIC_SHORT | ML_FAKEOUT_SHORT
    direction: str     # "long" | "short"
    close: float
    ema9: float
    ema21: float
    ema50: float
    ema150: float
    level: float       # support (long) or resistance (short) used
    confluence: int    # 0-100, higher = stock/sector/index agree more
    position: LukPosition
    reasons: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class MarketHealth:
    leading: int
    mediocre: int
    lagging: int
    leading_ratio: float
    regime: str        # "RISK_ON" | "NEUTRAL" | "RISK_OFF"
    reasons: tuple[str, ...] = field(default_factory=tuple)


# --------------------------------------------------------------------------
# Primitives
# --------------------------------------------------------------------------

def ema(series: pd.Series, span: int) -> pd.Series:
    return series.astype(float).ewm(span=span, adjust=False).mean()


def adr_pct(df: pd.DataFrame, window: int = 20) -> float:
    """Typical daily range as a fraction of price (his ADR yardstick).

    Median rather than mean, so the climax bars being measured do not
    inflate the yardstick they are measured against.
    """
    recent = df.iloc[-window:]
    ranges = (recent["high"] - recent["low"]) / recent["close"].clip(lower=1e-9)
    return float(ranges.median())


def anchored_vwap(df: pd.DataFrame, anchor_pos: int) -> float:
    """VWAP from a positional anchor bar (e.g. swing high/low) to the end."""
    sub = df.iloc[anchor_pos:]
    typical = (sub["high"] + sub["low"] + sub["close"]) / 3.0
    vol = sub["volume"].astype(float)
    if float(vol.sum()) <= 0:
        return float(sub["close"].iloc[-1])
    return float((typical * vol).sum() / vol.sum())


def _emas(df: pd.DataFrame) -> tuple[float, float, float, float]:
    close = df["close"]
    return (
        float(ema(close, 9).iloc[-1]),
        float(ema(close, 21).iloc[-1]),
        float(ema(close, 50).iloc[-1]),
        float(ema(close, 150).iloc[-1]),
    )


def _liquid_enough(df: pd.DataFrame, cfg: LukConfig) -> bool:
    if cfg.min_dollar_volume <= 0:
        return True
    recent = df.iloc[-20:]
    dollar_vol = float((recent["close"] * recent["volume"]).median())
    return dollar_vol >= cfg.min_dollar_volume


def size_position(
    entry_price: float,
    stop_price: float,
    capital: float,
    direction: str = "long",
    lot_size: int = 1,
    cfg: LukConfig = LukConfig(),
) -> LukPosition:
    """Shares = risk budget / stop distance, capped by max position weight."""
    if entry_price <= 0 or capital <= 0:
        return LukPosition(entry_price, stop_price, 0.0, 0, 0.0, 0.0, False, "价格或资金异常")
    stop_pct = (
        (entry_price - stop_price) / entry_price
        if direction == "long"
        else (stop_price - entry_price) / entry_price
    )
    if stop_pct <= 0:
        return LukPosition(entry_price, stop_price, stop_pct, 0, 0.0, 0.0, False, "止损方向错误")
    if stop_pct > cfg.max_stop_pct:
        return LukPosition(
            entry_price, stop_price, stop_pct, 0, 0.0, 0.0, False,
            f"止损宽 {stop_pct:.1%} > {cfg.max_stop_pct:.0%} 上限，放弃",
        )
    raw_amount = (capital * cfg.risk_per_trade) / stop_pct
    target = min(raw_amount, capital * cfg.max_pos_pct)
    shares = int(target // (entry_price * lot_size)) * lot_size
    amount = shares * entry_price
    note = (
        f"按{cfg.max_pos_pct:.0%}仓位上限封顶"
        if raw_amount > capital * cfg.max_pos_pct
        else f"标准{cfg.risk_per_trade:.1%}风险定仓"
    )
    return LukPosition(
        entry_price, stop_price, stop_pct, shares, amount,
        amount / capital, shares > 0, note if shares > 0 else "资金不足一手",
    )


# --------------------------------------------------------------------------
# Watchlist classification & market health (read leaders, not the index)
# --------------------------------------------------------------------------

def classify_watchlist(df: pd.DataFrame | None) -> str | None:
    """Leading: above 50 & 150 EMA. Lagging: below both. Else Mediocre."""
    if df is None or len(df) < 60:
        return None
    close = float(df["close"].iloc[-1])
    _, _, ema50, ema150 = _emas(df)
    if close > ema50 and close > ema150:
        return "LEADING"
    if close < ema50 and close < ema150:
        return "LAGGING"
    return "MEDIOCRE"


def market_health(
    watchlist: dict[str, pd.DataFrame],
    breadth_df: pd.DataFrame | None = None,
    benchmark_df: pd.DataFrame | None = None,
) -> MarketHealth:
    """Watchlist decay is the warning: former leaders slipping to mediocre.

    Optionally compares a breadth proxy (his IWM) against the benchmark
    (his QQQ): breadth lagging over 20 sessions argues for caution.
    """
    counts = {"LEADING": 0, "MEDIOCRE": 0, "LAGGING": 0}
    for df in watchlist.values():
        cls = classify_watchlist(df)
        if cls:
            counts[cls] += 1
    total = sum(counts.values())
    leading_ratio = counts["LEADING"] / total if total else 0.0

    reasons: list[str] = []
    score = leading_ratio
    if total:
        reasons.append(
            f"自选股 Leading {counts['LEADING']}/{total}"
            f"（Mediocre {counts['MEDIOCRE']} · Lagging {counts['LAGGING']}）"
        )

    if breadth_df is not None and benchmark_df is not None \
            and len(breadth_df) > 21 and len(benchmark_df) > 21:
        breadth_ret = float(breadth_df["close"].iloc[-1] / breadth_df["close"].iloc[-21] - 1)
        bench_ret = float(benchmark_df["close"].iloc[-1] / benchmark_df["close"].iloc[-21] - 1)
        if breadth_ret < bench_ret - 0.02:
            score -= 0.15
            reasons.append(f"广度指标落后基准 {bench_ret - breadth_ret:.1%}（20日），多头宜保守")
        elif breadth_ret > bench_ret:
            score += 0.05
            reasons.append("广度指标跑赢基准，参与度健康")

    if total == 0:
        regime = "NEUTRAL"
        reasons.append("自选股为空，无法判断")
    elif score >= 0.55:
        regime = "RISK_ON"
    elif score <= 0.30:
        regime = "RISK_OFF"
        reasons.append("龙头衰退明显，先保护收益")
    else:
        regime = "NEUTRAL"
    return MarketHealth(
        counts["LEADING"], counts["MEDIOCRE"], counts["LAGGING"],
        leading_ratio, regime, tuple(reasons),
    )


# --------------------------------------------------------------------------
# Confluence: stock, sector and index telling the same story
# --------------------------------------------------------------------------

def _trend_score(df: pd.DataFrame | None, direction: str) -> int:
    if df is None or len(df) < 60:
        return 0
    close = float(df["close"].iloc[-1])
    ema21 = float(ema(df["close"], 21).iloc[-1])
    ema50 = float(ema(df["close"], 50).iloc[-1])
    if direction == "long":
        return (15 if close > ema21 else 0) + (15 if close > ema50 else 0)
    return (15 if close < ema21 else 0) + (15 if close < ema50 else 0)


def _confluence(
    df: pd.DataFrame,
    sector_df: pd.DataFrame | None,
    index_df: pd.DataFrame | None,
    direction: str,
) -> int:
    score = 40  # the stock itself already passed its own setup checks
    score += _trend_score(sector_df, direction)
    score += _trend_score(index_df, direction)
    return min(score, 100)


# --------------------------------------------------------------------------
# Pullback long / rally short (the core ~80% of his trading)
# --------------------------------------------------------------------------

def evaluate_pullback_long(
    df: pd.DataFrame,
    sector_df: pd.DataFrame | None = None,
    index_df: pd.DataFrame | None = None,
    capital: float = 100_000.0,
    lot_size: int = 1,
    cfg: LukConfig = LukConfig(),
) -> LukSignal | None:
    """Strong name pulling back to rising support, then reclaiming it.

    Support candidates: 9 EMA, 21 EMA, anchored VWAP from the recent
    swing high. Confirmation: undercut-and-reclaim in the last two bars,
    or a bullish reversal candle closing above the prior high.
    """
    if df is None or len(df) < 80 or not _liquid_enough(df, cfg):
        return None
    close, open_, high, low = df["close"], df["open"], df["high"], df["low"]
    c_now = float(close.iloc[-1])
    ema9, ema21, ema50, ema150 = _emas(df)
    ema50_prev = float(ema(close, 50).iloc[-6])

    # Uptrend context: above a rising/flat 50 EMA, still a leader.
    if not (c_now > ema50 and ema50 >= ema50_prev * 0.998):
        return None
    # There must have been an impulse worth pulling back from.
    if float(high.iloc[-25:].max()) < ema21 * 1.03:
        return None

    swing_high_pos = int(high.iloc[-25:].values.argmax()) + len(df) - 25
    supports = {
        "9 EMA": ema9,
        "21 EMA": ema21,
        "锚定VWAP": anchored_vwap(df, swing_high_pos),
    }
    recent_low = float(low.iloc[-3:].min())
    touched = {
        name: lvl for name, lvl in supports.items()
        if lvl * (1 - cfg.support_tolerance - 0.015) <= recent_low <= lvl * (1 + cfg.support_tolerance)
        and c_now >= lvl
    }
    if not touched:
        return None
    level_name, level = max(touched.items(), key=lambda kv: kv[1])

    undercut_reclaim = recent_low < level <= c_now
    bullish_reversal = (
        c_now > float(open_.iloc[-1])
        and c_now > float(close.iloc[-2])
        and c_now > float(high.iloc[-2])
    )
    if not (undercut_reclaim or bullish_reversal):
        return None

    reasons = [f"回调至{level_name}支撑并收回"]
    if undercut_reclaim:
        reasons.append("undercut and reclaim 洗盘收回")
    # EMA convergence then curling up is his favourite variant.
    if abs(ema9 - ema21) / c_now <= 0.025 and ema9 >= float(ema(close, 9).iloc[-4]):
        reasons.append("9/21 EMA 收敛后拐头向上")
    confluence = _confluence(df, sector_df, index_df, "long")
    if sector_df is not None and index_df is not None:
        reasons.append(f"个股/行业/指数共振 {confluence}/100")

    stop = recent_low * 0.995
    pos = size_position(c_now, stop, capital, "long", lot_size, cfg)
    if not pos.valid:
        return None
    return LukSignal(
        "ML_PULLBACK_LONG", "long", c_now, ema9, ema21, ema50, ema150,
        level, confluence, pos, tuple(reasons),
    )


def evaluate_rally_short(
    df: pd.DataFrame,
    sector_df: pd.DataFrame | None = None,
    index_df: pd.DataFrame | None = None,
    capital: float = 100_000.0,
    lot_size: int = 1,
    cfg: LukConfig = LukConfig(),
) -> LukSignal | None:
    """Broken name rallying into falling resistance, then failing.

    Mirror of the pullback long. First rally into a falling 50 EMA is
    flagged: it can mark the intermediate trend change.
    """
    if df is None or len(df) < 80 or not _liquid_enough(df, cfg):
        return None
    close, open_, high, low = df["close"], df["open"], df["high"], df["low"]
    c_now = float(close.iloc[-1])
    ema9, ema21, ema50, ema150 = _emas(df)
    ema50_prev = float(ema(close, 50).iloc[-6])

    if not (c_now < ema50 and ema50 <= ema50_prev * 1.002):
        return None

    swing_low_pos = int(low.iloc[-25:].values.argmin()) + len(df) - 25
    resistances = {
        "9 EMA": ema9,
        "21 EMA": ema21,
        "50 EMA": ema50,
        "锚定VWAP": anchored_vwap(df, swing_low_pos),
    }
    recent_high = float(high.iloc[-3:].max())
    tested = {
        name: lvl for name, lvl in resistances.items()
        if lvl * (1 - cfg.support_tolerance) <= recent_high <= lvl * (1 + cfg.support_tolerance + 0.015)
        and c_now <= lvl
    }
    if not tested:
        return None
    level_name, level = min(tested.items(), key=lambda kv: kv[1])

    failed_reclaim = recent_high > level >= c_now
    bearish_reversal = (
        c_now < float(open_.iloc[-1])
        and c_now < float(close.iloc[-2])
        and c_now < float(low.iloc[-2])
    )
    if not (failed_reclaim or bearish_reversal):
        return None

    reasons = [f"反弹至下降{level_name}阻力并失败"]
    if level_name == "50 EMA":
        reasons.append("首次反弹至下降50 EMA，可能标志中期趋势改变")
    confluence = _confluence(df, sector_df, index_df, "short")
    if sector_df is not None and index_df is not None:
        reasons.append(f"个股/行业/指数共振 {confluence}/100")

    stop = recent_high * 1.005
    pos = size_position(c_now, stop, capital, "short", lot_size, cfg)
    if not pos.valid:
        return None
    return LukSignal(
        "ML_RALLY_SHORT", "short", c_now, ema9, ema21, ema50, ema150,
        level, confluence, pos, tuple(reasons),
    )


# --------------------------------------------------------------------------
# Climax tops: parabolic short & fake-out (UTAD)
# --------------------------------------------------------------------------

def detect_parabolic_short(
    df: pd.DataFrame,
    capital: float = 100_000.0,
    lot_size: int = 1,
    cfg: LukConfig = LukConfig(),
) -> LukSignal | None:
    """Climax extension + failed final gap-up.

    Daily-bar proxy for his intraday trigger: price stretched many ADRs
    above the 9 EMA after repeated gap-ups and a volume surge, and the
    latest gap-up (or push) fails with a red close under the prior low.
    """
    if df is None or len(df) < 80:
        return None
    close, open_, high, low, vol = df["close"], df["open"], df["high"], df["low"], df["volume"]
    c_now = float(close.iloc[-1])
    ema9, ema21, ema50, ema150 = _emas(df)
    adr = adr_pct(df)
    if adr <= 0:
        return None
    extension_adr = (c_now / ema9 - 1.0) / adr
    if extension_adr < cfg.parabolic_extension_adr:
        return None

    gaps_up = sum(
        1 for i in range(len(df) - 6, len(df))
        if float(open_.iloc[i]) > float(high.iloc[i - 1])
    )
    vol_surge = float(vol.iloc[-3:].max()) >= 1.8 * float(vol.iloc[-23:-3].mean())
    failed_push = c_now < float(open_.iloc[-1]) and c_now < float(low.iloc[-2])
    if gaps_up < 2 or not vol_surge or not failed_push:
        return None

    reasons = (
        f"高于9 EMA 约 {extension_adr:.0f} 倍 ADR，抛物线延伸",
        f"近6日 {gaps_up} 次向上跳空后最后一次失败",
        "放量宽幅蜡烛，动量衰竭",
    )
    stop = float(high.iloc[-3:].max()) * 1.005
    pos = size_position(c_now, stop, capital, "short", lot_size, cfg)
    if not pos.valid:
        return None
    return LukSignal(
        "ML_PARABOLIC_SHORT", "short", c_now, ema9, ema21, ema50, ema150,
        ema9, 40, pos, reasons,
    )


def detect_fakeout_short(
    df: pd.DataFrame,
    capital: float = 100_000.0,
    lot_size: int = 1,
    cfg: LukConfig = LukConfig(),
) -> LukSignal | None:
    """UTAD: parabolic run, sharp drop, recovery to the old high, failure.

    The pattern can look like a clean cup-and-handle or VCP; the parabolic
    background is what makes the second breakout unlikely to work.
    """
    if df is None or len(df) < 120:
        return None
    close, open_, high, low = df["close"], df["open"], df["high"], df["low"]
    c_now = float(close.iloc[-1])
    ema9, ema21, ema50, ema150 = _emas(df)

    window = df.iloc[-90:]
    peak_pos = int(window["high"].values.argmax()) + len(df) - 90
    peak = float(high.iloc[peak_pos])
    run_start = float(close.iloc[max(peak_pos - 60, 0)])
    parabolic_run = peak / run_start - 1.0 >= 0.80
    if not parabolic_run or peak_pos >= len(df) - 5:
        return None

    after = df.iloc[peak_pos + 1:]
    trough = float(after["low"].min())
    sharp_drop = trough <= peak * 0.85
    recovered = float(after["high"].max()) >= peak * 0.97
    # Failure: back under the 9 EMA with a red close under the prior low.
    failing_now = (
        c_now < ema9
        and c_now < float(open_.iloc[-1])
        and c_now < float(low.iloc[-2])
        and float(high.iloc[-10:].max()) >= peak * 0.97
    )
    if not (sharp_drop and recovered and failing_now):
        return None

    reasons = (
        "抛物线上涨后急跌，修复至旧高附近",
        "看似突破的形态失败，跌回9 EMA下方（UTAD）",
        "背景决定胜率：二次突破大概率失败",
    )
    # Invalidation is a reclaim of the 9 EMA / prior bar high, not the
    # old peak: a stop at the peak is usually too wide to size.
    stop = max(ema9, float(high.iloc[-2])) * 1.01
    pos = size_position(c_now, stop, capital, "short", lot_size, cfg)
    if not pos.valid:
        return None
    return LukSignal(
        "ML_FAKEOUT_SHORT", "short", c_now, ema9, ema21, ema50, ema150,
        peak, 40, pos, reasons,
    )


# --------------------------------------------------------------------------
# Exits & exposure
# --------------------------------------------------------------------------

def exit_signal(df: pd.DataFrame, direction: str = "long") -> tuple[str, tuple[str, ...]]:
    """Sell into strength, cover into weakness.

    Returns ("EXIT" | "TRIM" | "HOLD", reasons). Waiting for a deep
    21/50 EMA break gives back too much on fast names, so extension and
    failed pushes trigger trims first.
    """
    if df is None or len(df) < 60:
        return "HOLD", ("数据不足",)
    close, open_, low, high = df["close"], df["open"], df["low"], df["high"]
    c_now = float(close.iloc[-1])
    ema9, ema21, _, _ = _emas(df)
    adr = adr_pct(df)
    reasons: list[str] = []

    if direction == "long":
        if c_now < ema21:
            return "EXIT", ("跌破21 EMA，趋势破坏",)
        if adr > 0 and (c_now / ema9 - 1.0) / adr >= 2.5:
            reasons.append("远高于9 EMA，强势中减仓")
        if c_now < float(open_.iloc[-1]) and c_now < float(low.iloc[-2]):
            reasons.append("突破失败，跌破前低")
        if c_now < ema9:
            reasons.append("跌破9 EMA")
    else:
        if c_now > ema21:
            return "EXIT", ("收复21 EMA，空头逻辑破坏",)
        if adr > 0 and (ema9 / c_now - 1.0) / adr >= 2.5:
            reasons.append("远低于9 EMA，弱势中回补")
        if c_now > float(open_.iloc[-1]) and c_now > float(high.iloc[-2]):
            reasons.append("反弹收复前高")
        if c_now > ema9:
            reasons.append("收复9 EMA")

    if len(reasons) >= 2:
        return "EXIT", tuple(reasons)
    if reasons:
        return "TRIM", tuple(reasons)
    return "HOLD", ("趋势完好，持有",)


@dataclass(frozen=True)
class ExposurePlan:
    max_positions: int
    gross_exposure_cap: float
    risk_per_trade: float
    note: str


def exposure_plan(
    health: MarketHealth,
    account_growth: float = 0.0,
    in_drawdown: bool = False,
    cfg: LukConfig = LukConfig(),
) -> ExposurePlan:
    """Scale exposure fast when market + trader are ready; never in a hole.

    Position size grows slower than the account: after a double, risk per
    trade rises only part-way, because size-driven discipline slips are
    where big give-backs come from.
    """
    # Account doubled -> risk +50%, not +100%. Capped at 1.5x base.
    scale = min(1.0 + 0.5 * max(account_growth, 0.0), 1.5)
    risk = cfg.risk_per_trade * scale

    if in_drawdown or health.regime == "RISK_OFF":
        return ExposurePlan(3, 0.40, risk * 0.7,
                            "回撤期或龙头衰退：降敞口，先保护收益")
    if health.regime == "RISK_ON":
        return ExposurePlan(8, 1.60, risk,
                            "市场与状态共振：1-3天内快速铺开5-8个仓位")
    return ExposurePlan(5, 0.90, risk, "中性环境：精选形态，控制总敞口")
