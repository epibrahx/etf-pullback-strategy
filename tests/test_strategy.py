import numpy as np
import pandas as pd

from etf_pullback.strategy import (
    SectorEval,
    calculate_position,
    evaluate_etf,
    evaluate_stock_in_sector,
    select_top_sectors,
)


def _make_uptrend_df(n: int = 80, start: float = 10.0, step: float = 0.08, vol: float = 1_000_000.0) -> pd.DataFrame:
    dates = pd.date_range("2026-08-01", periods=n, freq="B").strftime("%Y-%m-%d")
    closes = np.array([start + i * step for i in range(n)], dtype=float)
    opens = closes - step * 0.4
    highs = closes + step * 0.5
    lows = opens - step * 0.3
    vols = np.full(n, vol, dtype=float)
    return pd.DataFrame({
        "date": dates, "open": opens, "high": highs,
        "low": lows, "close": closes, "volume": vols,
    })


def test_turtle_position_sizing_and_7pct_cap():
    # 500k capital, 1.0% risk = 5,000 RMB. Entry 20.0, local_low 19.5 -> stop_pct ~ 3.9625%
    plan = calculate_position(entry_price=20.0, local_low=19.5, capital=500_000, lot_size=100)
    assert plan.valid is True
    assert 0.039 < plan.stop_pct < 0.041
    # Target ~126,182 -> min(126,182, 100,000 20% cap) = 5,000 shares
    assert plan.shares == 5000
    assert plan.weight_pct <= 0.20

    # Extremely tight stop still respects 20% black-swan cap
    tight = calculate_position(entry_price=20.0, local_low=19.9, capital=500_000, lot_size=100)
    assert tight.valid is True
    assert tight.weight_pct <= 0.20

    # Wide stop (>7%) must be rejected to prevent chasing extended rebounds
    wide = calculate_position(entry_price=20.0, local_low=18.5, capital=500_000, lot_size=100)
    assert wide.valid is False
    assert wide.shares == 0


def test_etf_stage2_and_breadth_filter():
    etf_df = _make_uptrend_df(80, start=1.0, step=0.008)
    strong_h = _make_uptrend_df(80, start=20.0, step=0.2)
    weak_h = _make_uptrend_df(80, start=30.0, step=-0.2)

    # 6 strong, 2 weak -> 75% breadth >= 60% -> qualified
    holdings_ok = {f"s{i}": strong_h for i in range(6)} | {f"w{i}": weak_h for i in range(2)}
    ev_ok = evaluate_etf("512480", "半导体ETF", etf_df, holdings_ok)
    assert ev_ok is not None
    assert ev_ok.is_stage2 is True
    assert ev_ok.breadth_ratio == 0.75
    assert ev_ok.qualified is True

    # 2 strong, 6 weak (giant stock distortion) -> 25% breadth < 60% -> rejected
    holdings_bad = {f"s{i}": strong_h for i in range(2)} | {f"w{i}": weak_h for i in range(6)}
    ev_bad = evaluate_etf("512480", "半导体ETF", etf_df, holdings_bad)
    assert ev_bad is not None
    assert ev_bad.qualified is False
    assert select_top_sectors([ev_ok, ev_bad], top_n=2) == [ev_ok]


def test_pullback_buy_and_falling_knife_rejection():
    df = _make_uptrend_df(80, start=20.0, step=0.25, vol=1_000_000.0)
    # Create prior impulse peak around bar -8, then low-volume pullback to MA20, then right-side bullish candle today
    df.loc[70:74, "close"] += 2.2
    df.loc[70:74, "high"] += 2.5
    df.loc[72, "volume"] = 2_500_000.0  # peak impulse volume

    ma20_approx = float(df["close"].iloc[-20:-1].mean())
    # Yesterday: low-volume test of MA20
    df.loc[78, "open"] = ma20_approx * 1.005
    df.loc[78, "high"] = ma20_approx * 1.008
    df.loc[78, "low"] = ma20_approx * 0.995
    df.loc[78, "close"] = ma20_approx * 0.998
    df.loc[78, "volume"] = 600_000.0  # < 50% of 2.5M peak

    # Today: right-side bullish reversal candle closing above yesterday's high
    df.loc[79, "open"] = ma20_approx * 0.999
    df.loc[79, "low"] = ma20_approx * 0.996
    df.loc[79, "close"] = ma20_approx * 1.018
    df.loc[79, "high"] = ma20_approx * 1.022
    df.loc[79, "volume"] = 1_100_000.0

    sector = SectorEval("512480", "半导体ETF", 1.5, 1.45, 1.3, 0.05, 0.15, 0.10, True, 0.8, True)
    sig = evaluate_stock_in_sector("002371", "北方华创", df, sector, capital=500_000, lot_size=100)
    assert sig is not None
    assert sig.signal_type == "PULLBACK_BUY"
    assert sig.position.valid is True

    # If today is a heavy-volume red falling knife instead -> never trigger PULLBACK_BUY
    knife = df.copy()
    knife.loc[79, "open"] = ma20_approx * 1.01
    knife.loc[79, "close"] = ma20_approx * 0.985
    knife.loc[79, "low"] = ma20_approx * 0.980
    knife.loc[79, "volume"] = 2_600_000.0
    sig_knife = evaluate_stock_in_sector("002371", "北方华创", knife, sector, capital=500_000, lot_size=100)
    assert sig_knife is None or sig_knife.signal_type != "PULLBACK_BUY"


def test_wyckoff_spring_buy():
    # Uptrend into a 30-day horizontal box [48.0, 52.0], brief shakeout to 47.4 yesterday, bullish reclaim to 48.6 today
    df = _make_uptrend_df(80, start=30.0, step=0.35, vol=1_000_000.0)
    for i in range(50, 78):
        df.loc[i, "open"] = 49.5
        df.loc[i, "close"] = 50.0
        df.loc[i, "high"] = 51.2
        df.loc[i, "low"] = 48.0

    # Yesterday: shakeout below 48.0 box low (within 3.5%)
    df.loc[78, "open"] = 48.3
    df.loc[78, "high"] = 48.5
    df.loc[78, "low"] = 47.3
    df.loc[78, "close"] = 47.8

    # Today: right-side bullish candle reclaiming > 48.0
    df.loc[79, "open"] = 47.9
    df.loc[79, "low"] = 47.7
    df.loc[79, "close"] = 48.8
    df.loc[79, "high"] = 49.0

    sector = SectorEval("515880", "通信ETF", 1.2, 1.18, 1.1, -0.01, 0.08, 0.035, True, 0.75, True)
    sig = evaluate_stock_in_sector("300308", "中际旭创", df, sector, capital=500_000, lot_size=100)
    assert sig is not None
    assert sig.signal_type == "SPRING_BUY"
    assert sig.position.valid is True


def test_dashboard_html_renders_structured_sections():
    from etf_pullback.cli import MarketScanResult, build_stock_detail_payload, render_dashboard_html
    from etf_pullback.decision import DecisionRecord

    sec = SectorEval("512800", "银行ETF", 0.90, 0.89, 0.876, 0.012, 0.078, 0.045, True, 1.0, True)
    pos = calculate_position(13.63, 13.40, capital=500_000, lot_size=100)
    stock_df = _make_uptrend_df(80, start=10.0, step=0.05)
    sig = evaluate_stock_in_sector("600919", "江苏银行", stock_df, sec, capital=500_000, lot_size=100)
    res = MarketScanResult(
        market="CN",
        as_of_date="2026-12-08",
        capital=500_000.0,
        currency="¥",
        regime_bullish=True,
        benchmarks=[("510300", "沪深300ETF", 4.088, 4.252, False)],
        all_sectors=[sec],
        top_sectors=[sec],
        buy_signals=[],
        watch_signals=[sig] if sig else [],
        quotes={"600919": stock_df},
    )
    doc = render_dashboard_html([res], active_market="CN")
    assert "ETF Pullback Scanner" in doc
    assert "主战场行业 ETF" in doc
    assert 'id="inspector"' in doc
    assert "510300" in doc
    assert pos.valid is True

    rec = DecisionRecord("2026-12-08", "CN", "BUY", "600919", "江苏银行", 13.63, 1000, 13630.0, 0.0, "test", 500000.0)
    payload = build_stock_detail_payload(res, "600919", decisions=[rec], fetch_30m=False)
    assert payload["code"] == "600919"
    assert len(payload["daily"]) == 80
    assert payload["markers"][0]["kind"] == "buy"


def test_autonomous_decision_lifecycle(tmp_path):
    from etf_pullback.cli import MarketScanResult
    from etf_pullback.decision import load_recent_decisions, run_decision_cycle
    from etf_pullback.strategy import StockSignal

    # Day 1: Trigger BUY on 603259
    pos_plan = calculate_position(entry_price=100.0, local_low=96.0, capital=500_000, lot_size=100)
    sig = StockSignal(
        code="603259", name="药明康德", etf_code="512010", etf_name="医药ETF",
        signal_type="PULLBACK_BUY", close=100.0, ma20=98.0, ma60=90.0,
        ret_20d=0.06, ret_60d=0.15, rs_vs_etf_20d=0.04, vol_shrink_ratio=0.42,
        support_level=98.0, position=pos_plan,
    )
    etf_up = _make_uptrend_df(65, start=0.35, step=0.002)
    scan1 = MarketScanResult(
        market="CN", as_of_date="2026-12-08", capital=500_000.0, currency="¥",
        regime_bullish=True, benchmarks=[], all_sectors=[], top_sectors=[],
        buy_signals=[sig], watch_signals=[], quotes={"512010": etf_up},
    )
    state, recs1 = run_decision_cycle(scan1, state_dir=tmp_path)
    assert len(state.positions) == 1
    assert recs1[0].action == "BUY"
    assert recs1[0].shares == 900  # 500k * 1.0% / 5.44% = 91,911 -> 900 shares

    # Idempotency on same trading day, while still syncing mark-to-market latest price
    stock_intraday = _make_uptrend_df(25, start=95.0, step=0.2)
    stock_intraday.loc[24, "close"] = 104.0
    scan1_mtm = MarketScanResult(
        market="CN", as_of_date="2026-12-08", capital=500_000.0, currency="¥",
        regime_bullish=True, benchmarks=[], all_sectors=[], top_sectors=[],
        buy_signals=[sig], watch_signals=[], quotes={"603259": stock_intraday, "512010": etf_up},
    )
    state_dup, recs_dup = run_decision_cycle(scan1_mtm, state_dir=tmp_path)
    assert recs_dup == []
    assert len(state_dup.positions) == 1
    assert state_dup.positions[0].last_price == 104.0
    assert state_dup.positions[0].unrealized_pnl == (104.0 - 100.0) * 900
    assert abs(state_dup.positions[0].unrealized_pnl_pct - 0.04) < 1e-6

    # Day 2: Price surges to 122 (+22% above MA20=100, > 1.5R) -> SELL_CLIMAX_HALF + MOVE_STOP_BE
    stock_surge = _make_uptrend_df(25, start=95.0, step=0.2)
    stock_surge["close"] = 100.0
    stock_surge.loc[24, "close"] = 122.0
    scan2 = MarketScanResult(
        market="CN", as_of_date="2026-12-09", capital=500_000.0, currency="¥",
        regime_bullish=True, benchmarks=[], all_sectors=[], top_sectors=[],
        buy_signals=[], watch_signals=[], quotes={"603259": stock_surge, "512010": etf_up},
    )
    state2, recs2 = run_decision_cycle(scan2, state_dir=tmp_path)
    actions2 = {r.action for r in recs2}
    assert "SELL_CLIMAX_HALF" in actions2
    assert "MOVE_STOP_BE" in actions2
    assert state2.positions[0].shares == 500  # 900 - 400 (half of 9 lots)
    assert state2.positions[0].current_stop == 100.0

    # Day 3: Price drops below breakeven stop (99.0 <= 100.0) -> SELL_STOP
    stock_drop = stock_surge.copy()
    stock_drop.loc[24, "close"] = 99.0
    scan3 = MarketScanResult(
        market="CN", as_of_date="2026-12-10", capital=500_000.0, currency="¥",
        regime_bullish=True, benchmarks=[], all_sectors=[], top_sectors=[],
        buy_signals=[], watch_signals=[], quotes={"603259": stock_drop, "512010": etf_up},
    )
    state3, recs3 = run_decision_cycle(scan3, state_dir=tmp_path)
    assert recs3[0].action == "SELL_STOP"
    assert state3.positions == []
    assert len(load_recent_decisions(tmp_path / "decisions_cn.jsonl", limit=10)) >= 4


def test_30m_trigger_evaluation():
    from etf_pullback.strategy import evaluate_30m_trigger

    df30 = _make_uptrend_df(30, start=20.0, step=0.05, vol=200_000.0)
    # Last 30m bar: bullish candle above both prev close and 30m MA20 with 1.5x volume
    ma20 = float(df30["close"].iloc[-20:].mean())
    ref = max(ma20, float(df30.loc[28, "close"]))
    df30.loc[29, "open"] = ref * 0.995
    df30.loc[29, "close"] = ref * 1.015
    df30.loc[29, "high"] = ref * 1.018
    df30.loc[29, "low"] = ref * 0.992
    df30.loc[29, "volume"] = 300_000.0
    sig = evaluate_30m_trigger(df30)
    assert sig is not None
    assert sig.ready is True
    assert "30m站上MA20" in sig.note

    # Below 30m MA20 -> not ready
    df30_weak = df30.copy()
    df30_weak.loc[29, "close"] = ma20 * 0.98
    sig_weak = evaluate_30m_trigger(df30_weak)
    assert sig_weak is not None
    assert sig_weak.ready is False


def test_joinquant_script_compiles_and_runs_with_mock_api():
    import importlib.util
    import sys
    from types import ModuleType, SimpleNamespace

    fake_jq = ModuleType("jqdata")
    fake_jq.run_daily = lambda *a, **kw: None
    fake_jq.set_benchmark = lambda *a, **kw: None
    fake_jq.set_option = lambda *a, **kw: None
    fake_jq.set_order_cost = lambda *a, **kw: None
    fake_jq.OrderCost = lambda **kw: None
    fake_jq.log = SimpleNamespace(set_level=lambda *a: None)
    fake_jq.g = SimpleNamespace()
    fake_jq.attribute_history = lambda *a, **kw: None
    fake_jq.get_bars = lambda *a, **kw: None
    fake_jq.order = lambda *a, **kw: None
    fake_jq.order_target = lambda *a, **kw: None
    fake_jq.LimitOrderStyle = lambda p: ("limit", p)
    fake_jq.get_current_data = lambda: {}
    sys.modules["jqdata"] = fake_jq

    spec = importlib.util.spec_from_file_location("joinquant_strategy", "scripts/joinquant_strategy.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert mod.jq_code("512480") == "512480.XSHG"
    assert mod.jq_code("300308") == "300308.XSHE"
    ctx = SimpleNamespace(portfolio=SimpleNamespace(positions={}, total_value=500000.0, available_cash=500000.0))
    mod.initialize(ctx)
    mod.pre_market_scan(ctx)
    mod.handle_data(ctx, {})
    mod.intraday_climax_check(ctx)
    mod.tail_trade(ctx)
    mod.on_strategy_end(ctx)

    # Verify intraday climax detector triggers on +2σ + 3x slot volume + upper wick, and skips clean breakout bar
    base_c = [100.0 + (i % 3) * 0.1 for i in range(47)]
    df_climax = pd.DataFrame({
        "open": base_c + [100.5],
        "high": [x + 0.2 for x in base_c] + [103.5],
        "low": [x - 0.2 for x in base_c] + [100.4],
        "close": base_c + [101.8],
        "volume": [1000.0] * 47 + [3500.0],
    })
    hit = mod._check_climax_on_bars(df_climax, bars_per_day=8)
    assert hit is not None and hit[1] >= 2.0 and hit[2] >= 2.8 and hit[3] >= 0.30

    df_clean_bo = df_climax.copy()
    df_clean_bo.loc[47, "high"] = 101.85  # negligible upper wick -> clean breakout, hold
    assert mod._check_climax_on_bars(df_clean_bo, bars_per_day=8) is None


def test_smart_orders_generation(tmp_path):
    from etf_pullback.cli import MarketScanResult
    from etf_pullback.decision import (
        PortfolioState,
        Position,
        process_intraday_orders,
        save_portfolio,
        sync_smart_orders,
    )

    from etf_pullback.strategy import StockSignal

    sec = SectorEval("512800", "银行ETF", 0.90, 0.89, 0.876, 0.012, 0.078, 0.045, True, 1.0, True)
    pos_watch = calculate_position(entry_price=13.60, local_low=13.20, capital=500_000, lot_size=100)
    sig_watch = StockSignal(
        code="600919", name="江苏银行", etf_code="512800", etf_name="银行ETF",
        signal_type="WATCH_NEAR_SUPPORT", close=13.60, ma20=13.50, ma60=12.80,
        ret_20d=0.04, ret_60d=0.10, rs_vs_etf_20d=0.028, vol_shrink_ratio=0.45,
        support_level=13.50, position=pos_watch,
    )

    held_df = _make_uptrend_df(30, start=25.0, step=0.1)
    held_pos = Position(
        code="601225", name="陕西煤业", etf_code="512890", etf_name="红利低波ETF",
        entry_date="2026-12-08", entry_price=28.52, shares=2500,
        initial_stop=26.53, current_stop=26.53, breakeven_price=30.51, last_price=28.91,
    )
    state = PortfolioState(market="CN", currency="¥", initial_capital=500_000.0, cash=428_700.0, lot_size=100, positions=[held_pos])
    save_portfolio(tmp_path / "portfolio_cn.json", state)
    scan = MarketScanResult(
        market="CN", as_of_date="2026-12-09", capital=500_000.0, currency="¥",
        regime_bullish=True, benchmarks=[], all_sectors=[sec], top_sectors=[sec],
        buy_signals=[], watch_signals=[sig_watch], quotes={"601225": held_df},
    )
    # Default sync disables ambush BUY_TRIGGER (validated in JoinQuant)
    orders_default = sync_smart_orders(scan, state, state_dir=tmp_path)
    assert "BUY_TRIGGER" not in {o.category for o in orders_default}

    orders = sync_smart_orders(scan, state, state_dir=tmp_path, enable_ambush=True)
    cats = {o.category for o in orders}
    assert {"STOP_LOSS", "MOVE_BE", "CLIMAX_HALF", "BUY_TRIGGER"} <= cats

    buy_order = next(o for o in orders if o.category == "BUY_TRIGGER")
    # Intraday tick: 600919 crosses buy trigger; 601225 hits 1R intraday (ignored until EOD 1.5R)
    st2, orders2, recs2 = process_intraday_orders(
        "CN", tmp_path, {"600919": buy_order.trigger_price + 0.05, "601225": 30.60}, now_str="2026-12-09 10:30"
    )
    acts = {r.action for r in recs2}
    assert "AUTO_BUY" in acts
    assert "AUTO_MOVE_BE" not in acts
    assert any(p.code == "600919" for p in st2.positions)
    assert any(o.order_id == "SL-600919" and o.status == "ACTIVE" for o in orders2)

    # Same-day T+1 lock: 600919 cannot be stopped out on entry_date 2026-12-09
    st_t1, _, recs_t1 = process_intraday_orders("CN", tmp_path, {"600919": 10.0}, now_str="2026-12-09 14:00")
    assert all(r.code != "600919" for r in recs_t1)
    assert any(p.code == "600919" for p in st_t1.positions)

    # Intraday climax full-exit triggers on 601225 (entered 2026-12-08, past T+1)
    st3, _, recs3 = process_intraday_orders(
        "CN", tmp_path, {"601225": 31.20}, now_str="2026-12-09 14:15",
        climax_signals={"601225": ("30M", 31.20, 2.45, 3.60, 0.42)},
    )
    assert any(r.action == "AUTO_CLIMAX_EXIT" and r.code == "601225" for r in recs3)
    assert all(p.code != "601225" for p in st3.positions)


def test_kline_drill_filters_date_and_preserves_ma():
    from etf_pullback.cli import build_kline_drill_payload

    # 30 bars across 4 trading days so rolling MA20 is populated on the target day
    dates_30m = [
        f"2026-12-{8 + i // 8:02d} {10 + (i % 8) // 2:02d}:{'00' if i % 2 == 0 else '30'}"
        for i in range(30)
    ]
    df_30m = pd.DataFrame({
        "date": dates_30m,
        "open": [10.0 + i * 0.1 for i in range(30)],
        "high": [10.2 + i * 0.1 for i in range(30)],
        "low": [9.9 + i * 0.1 for i in range(30)],
        "close": [10.1 + i * 0.1 for i in range(30)],
        "volume": [1000.0] * 30,
    })
    df_60m = df_30m.iloc[::2].reset_index(drop=True)
    calls: list[int] = []

    def fake_fetcher(market: str, code: str, scale: int = 30):
        calls.append(scale)
        return df_30m if scale == 30 else df_60m

    cache: dict = {}
    p1 = build_kline_drill_payload("CN", "601225", "2026-12-11", intraday_cache=cache, fetcher=fake_fetcher)
    assert p1["date"] == "2026-12-11"
    assert len(p1["m30"]) == 6
    assert len(p1["m60"]) == 3
    assert all(b["ma20"] is not None for b in p1["m30"])
    assert calls == [30, 60]

    # Second drill on another day hits cache without calling fetcher again
    p2 = build_kline_drill_payload("CN", "601225", "2026-12-10", intraday_cache=cache, fetcher=fake_fetcher)
    assert len(p2["m30"]) == 8
    assert calls == [30, 60]
