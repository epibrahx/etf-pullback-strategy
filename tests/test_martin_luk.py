import numpy as np
import pandas as pd

from etf_pullback.martin_luk import (
    LukConfig,
    MarketHealth,
    classify_watchlist,
    detect_fakeout_short,
    detect_parabolic_short,
    ema,
    evaluate_pullback_long,
    evaluate_rally_short,
    exit_signal,
    exposure_plan,
    market_health,
    size_position,
)


def _df(closes, volumes=None, spread=0.004):
    closes = np.asarray(closes, dtype=float)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) * (1 + spread)
    lows = np.minimum(opens, closes) * (1 - spread)
    vols = np.full(len(closes), 2_000_000.0) if volumes is None else np.asarray(volumes, dtype=float)
    dates = pd.date_range("2025-01-01", periods=len(closes), freq="B").strftime("%Y-%m-%d")
    return pd.DataFrame({
        "date": dates, "open": opens, "high": highs,
        "low": lows, "close": closes, "volume": vols,
    })


def _uptrend(n=170, start=20.0, step=0.15):
    return _df([start + i * step for i in range(n)])


def _downtrend(n=170, start=60.0, step=0.15):
    return _df([start - i * step for i in range(n)])


def test_luk_sizing_uses_03pct_risk_and_22pct_cap():
    # 100k capital, 0.3% risk = 300. Entry 50, stop 48 (4%) -> 7,500 raw,
    # under the 22% cap.
    pos = size_position(50.0, 48.0, capital=100_000)
    assert pos.valid is True
    assert pos.shares == 150
    assert pos.weight_pct <= 0.22

    # Very tight stop: raw size explodes, 22% cap binds instead.
    tight = size_position(50.0, 49.8, capital=100_000)
    assert tight.valid is True
    assert tight.weight_pct <= 0.22

    # Wide stop rejected; wrong-side stop rejected for shorts too.
    assert size_position(50.0, 45.0, capital=100_000).valid is False
    assert size_position(50.0, 49.0, capital=100_000, direction="short").valid is False
    short = size_position(50.0, 52.0, capital=100_000, direction="short")
    assert short.valid is True and short.shares == 150


def test_watchlist_classification_and_decay():
    assert classify_watchlist(_uptrend()) == "LEADING"
    assert classify_watchlist(_downtrend()) == "LAGGING"

    healthy = {f"s{i}": _uptrend() for i in range(7)} | {f"w{i}": _downtrend() for i in range(3)}
    health = market_health(healthy)
    assert health.regime == "RISK_ON"
    assert health.leading == 7

    decayed = {f"s{i}": _uptrend() for i in range(2)} | {f"w{i}": _downtrend() for i in range(8)}
    health = market_health(decayed)
    assert health.regime == "RISK_OFF"
    assert health.leading_ratio == 0.2


def test_pullback_long_undercut_and_reclaim():
    df = _uptrend()
    ema21 = float(ema(df["close"], 21).iloc[-3])
    # Two quiet pullback bars dipping under the 21 EMA, then reclaim today.
    df.loc[167, ["open", "high", "low", "close"]] = [ema21 * 1.01, ema21 * 1.012, ema21 * 0.995, ema21 * 1.0]
    df.loc[168, ["open", "high", "low", "close"]] = [ema21 * 1.0, ema21 * 1.004, ema21 * 0.99, ema21 * 0.998]
    df.loc[169, ["open", "high", "low", "close"]] = [ema21 * 1.0, ema21 * 1.03, ema21 * 0.997, ema21 * 1.025]

    sig = evaluate_pullback_long(df, sector_df=_uptrend(), index_df=_uptrend(),
                                 capital=100_000)
    assert sig is not None
    assert sig.signal_type == "ML_PULLBACK_LONG"
    assert sig.direction == "long"
    assert sig.confluence == 100
    assert sig.position.valid is True
    assert sig.position.weight_pct <= 0.22

    # Same shape but today keeps falling: no confirmation, no trade.
    knife = df.copy()
    knife.loc[169, ["open", "high", "low", "close"]] = [ema21 * 1.0, ema21 * 1.002, ema21 * 0.96, ema21 * 0.965]
    assert evaluate_pullback_long(knife, capital=100_000) is None


def test_rally_short_into_falling_resistance():
    df = _downtrend()
    ema21 = float(ema(df["close"], 21).iloc[-3])
    df.loc[167, ["open", "high", "low", "close"]] = [ema21 * 0.99, ema21 * 1.005, ema21 * 0.988, ema21 * 1.0]
    df.loc[168, ["open", "high", "low", "close"]] = [ema21 * 1.0, ema21 * 1.01, ema21 * 0.996, ema21 * 1.002]
    df.loc[169, ["open", "high", "low", "close"]] = [ema21 * 1.0, ema21 * 1.003, ema21 * 0.97, ema21 * 0.975]

    sig = evaluate_rally_short(df, sector_df=_downtrend(), index_df=_downtrend(),
                               capital=100_000)
    assert sig is not None
    assert sig.signal_type == "ML_RALLY_SHORT"
    assert sig.direction == "short"
    assert sig.position.stop_price > sig.close


def test_parabolic_short_after_failed_gap():
    closes = [50.0 + i * 0.05 for i in range(160)]
    price = closes[-1]
    for _ in range(6):  # repeated gap-up climax bars
        price *= 1.045
        closes.append(price)
    closes.append(price * 0.955)  # final push fails
    df = _df(closes, spread=0.002)
    # Force true gaps (open above prior high) and a volume surge at the top.
    for i in range(160, 166):
        df.loc[i, "open"] = float(df.loc[i - 1, "high"]) * 1.01
        df.loc[i, "high"] = max(float(df.loc[i, "close"]), float(df.loc[i, "open"])) * 1.002
        df.loc[i, "volume"] = 6_000_000.0
    df.loc[166, "open"] = float(df.loc[165, "close"]) * 1.01
    df.loc[166, "high"] = float(df.loc[166, "open"]) * 1.002
    df.loc[166, "low"] = float(df.loc[166, "close"]) * 0.998
    df.loc[166, "volume"] = 6_000_000.0

    sig = detect_parabolic_short(df, capital=100_000)
    assert sig is not None
    assert sig.signal_type == "ML_PARABOLIC_SHORT"
    assert sig.direction == "short"


def test_fakeout_short_utad():
    closes = [10.0 + i * 0.02 for i in range(80)]            # base
    closes += list(np.linspace(closes[-1], 30.0, 40))        # parabolic run
    closes += list(np.linspace(30.0, 22.0, 10))              # sharp drop
    closes += list(np.linspace(22.0, 29.6, 15))              # recovery to old high
    closes += [29.2, 28.7, 28.0]                             # failure
    df = _df(closes, spread=0.003)

    sig = detect_fakeout_short(df, capital=100_000)
    assert sig is not None
    assert sig.signal_type == "ML_FAKEOUT_SHORT"


def test_exit_signal_sells_into_strength_and_covers_weakness():
    df = _uptrend()
    # Climax bar far above the 9 EMA with a failed push.
    last = float(df["close"].iloc[-1])
    df.loc[169, ["open", "high", "low", "close"]] = [last * 1.05, last * 1.06, last * 1.01, last * 1.02]
    action, _ = exit_signal(df, "long")
    assert action in ("TRIM", "EXIT")

    calm = _uptrend()
    action, _ = exit_signal(calm, "long")
    assert action == "HOLD"


def test_exposure_scales_slower_than_account_and_shrinks_in_drawdown():
    risk_on = MarketHealth(7, 2, 1, 0.7, "RISK_ON", ())
    plan = exposure_plan(risk_on, account_growth=1.0)  # account doubled
    assert plan.max_positions == 8
    # Risk rises only part-way: 0.3% -> 0.45%, not 0.6%.
    assert abs(plan.risk_per_trade - 0.0045) < 1e-9

    defensive = exposure_plan(risk_on, account_growth=1.0, in_drawdown=True)
    assert defensive.max_positions == 3
    assert defensive.gross_exposure_cap < plan.gross_exposure_cap

    risk_off = MarketHealth(1, 3, 6, 0.1, "RISK_OFF", ())
    assert exposure_plan(risk_off).max_positions == 3


def test_liquidity_filter_blocks_thin_names():
    df = _uptrend()
    df["volume"] = 1_000.0  # ~40k dollar volume, far below the floor
    cfg = LukConfig(min_dollar_volume=100_000_000)
    assert evaluate_pullback_long(df, capital=100_000, cfg=cfg) is None
