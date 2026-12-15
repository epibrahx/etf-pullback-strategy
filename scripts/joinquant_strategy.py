"""JoinQuant (聚宽) Single-File Backtest Strategy.

使用方法:
1. 登录聚宽 (https://www.joinquant.com) -> 策略研究 -> 新建策略。
2. 将本文件全部内容复制粘贴进策略编辑器。
3. 回测参数设置:
   - 回测频率: **分钟 (Minute)** (盘中 30m/60m 高潮止盈 + 14:50 尾盘撮合)
   - 建议区间: 近两年 (如 2024-12-01 至 2026-12-15)
   - 初始资金: 500000
4. 通过修改顶部开关做 A/B 对照:
   - `MODE`:
     * "baseline"         : 当前线上版 (日线 MA20 缩量回踩 / 威科夫弹簧)
     * "range_filter"     : 通用箱体分位过滤 (新增 40 日价格区间 RangePos <= 0.60)
     * "m30_volume_price" : 去均线化纯量价 (日线 -3%~-12% 回调区 + 30m 缩量止跌放量反包)
   - `EXIT_MODE`:
     * "intraday_climax"  : 融合版 (日线连续K线与MA20正相关 + 30m/60m 冲出+2σ + 同槽巨量 + 滞涨上影/收阴 -> 清仓等回归)
     * "baseline"         : 旧版 (1R保本 + 偏离MA20>=20%减半 + 破MA20清仓)
"""

from jqdata import *  # noqa: F403
import numpy as np

# === 策略模式开关 ===
MODE = "baseline"             # "baseline" | "range_filter" | "m30_volume_price"
EXIT_MODE = "intraday_climax" # "intraday_climax" | "baseline"
BE_MODE = "be_1.5r"           # "off" | "be_1.5r" (尾盘1.5R保本) | "half_1r" | "full_1r"
ENABLE_AMBUSH = False         # False: 仅尾盘右侧确认买入 (聚宽实证最优) | True: 开启盘中埋伏单
CONFIRM_30M = False           # 聚宽实证已Pass(过滤掉75%低吸买点导致转亏)，保持 False
RISK_PER_TRADE = 0.01
MAX_POS_PCT = 0.20
MAX_POSITIONS = 99
MAX_SECTOR_PCT = 1.00
MAX_STOP_PCT = 0.07
STOP_BUFFER = 0.015

# === 多周期量价高潮清仓参数 (仅 EXIT_MODE == "intraday_climax" 生效) ===
CLIMAX_CORR_DAYS = 10         # 日线收盘价与 MA20 相关性窗口
CLIMAX_CORR_MIN = 0.65        # 连续K线与 MA20 显著正相关阈值
CLIMAX_Z_MIN = 2.0            # 30m/60m 偏离均线标准差倍数 (+2σ 布林上轨外)
CLIMAX_VR_MIN = 2.8           # 同时间槽位量比阈值 (对比前10日同时段均量)
CLIMAX_UWICK_MIN = 0.30       # 滞涨过滤: 上影线占比 >= 30% 或收阴 (避开光头起爆阳线)
CLIMAX_CHECK_TIMES = ("10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "14:55")
CLIMAX_60M_TIMES = {"10:30", "11:30", "14:00", "14:55"}


def jq_code(code):
    return f"{code}.XSHG" if code.startswith(("5", "6")) else f"{code}.XSHE"


CN_BENCHMARKS = [
    ("510300", "沪深300ETF"),
    ("510500", "中证500ETF"),
    ("512100", "中证1000ETF"),
    ("159915", "创业板ETF"),
]

CN_SECTORS = [
    ("512480", "半导体ETF", ["688981", "002371", "688041", "688256", "603501", "688012", "688008", "603986"]),
    ("515880", "通信ETF", ["300308", "300502", "000063", "601138", "300394", "600522", "600487", "300628"]),
    ("512720", "计算机ETF", ["002230", "688111", "300033", "600570", "603019", "000977", "000938", "600845"]),
    ("159732", "消费电子ETF", ["002475", "000725", "688036", "002241", "300433", "002938", "002384", "002600"]),
    ("516010", "游戏传媒ETF", ["002027", "300418", "002555", "002602", "002517", "300002", "300251", "300413"]),
    ("515790", "光伏ETF", ["300274", "601012", "002129", "600438", "688223", "688599", "002459", "605117"]),
    ("159755", "电池ETF", ["300750", "002594", "300014", "002050", "002460", "002709", "002340", "603659"]),
    ("516110", "汽车ETF", ["002594", "601127", "601633", "000625", "600104", "600660", "601689", "002920"]),
    ("562500", "机器人ETF", ["300124", "688169", "002236", "688777", "688017", "002472", "002747", "300024"]),
    ("512660", "军工ETF", ["600150", "600760", "600893", "002179", "000768", "600862", "300699", "600372"]),
    ("512010", "医药ETF", ["600276", "300760", "603259", "600436", "300015", "688271", "002422", "688235"]),
    ("560080", "中药ETF", ["000538", "600436", "000423", "600085", "000999", "600332", "002603", "600566"]),
    ("512400", "有色金属ETF", ["601899", "601600", "603993", "600547", "600111", "600489", "603799", "000807"]),
    ("515220", "煤炭ETF", ["601088", "601225", "600188", "601898", "000983", "601699", "600985", "601666"]),
    ("159870", "化工ETF", ["600309", "000792", "600989", "600160", "600426", "002493", "600346", "002601"]),
    ("159611", "电力ETF", ["600900", "601985", "600905", "600886", "600795", "600011", "600674", "003816"]),
    ("512880", "证券ETF", ["600030", "300059", "601688", "601211", "600999", "000776", "601995", "601066"]),
    ("512800", "银行ETF", ["600036", "601166", "601398", "601328", "601288", "600919", "002142", "000001"]),
    ("512890", "红利低波ETF", ["601088", "601225", "601328", "601288", "601006", "600019", "600028", "600585"]),
    ("515170", "食品饮料ETF", ["600519", "000858", "600887", "000568", "600809", "603288", "002304", "605499"]),
    ("159996", "家电ETF", ["000333", "000651", "600690", "002050", "688169", "600060", "000921", "002032"]),
    ("516970", "基建50ETF", ["601668", "601390", "601186", "601800", "601669", "601618", "601117", "600039"]),
    ("512200", "房地产ETF", ["600048", "000002", "001979", "600515", "600895", "002244", "600325", "601155"]),
    ("159662", "交运ETF", ["601919", "601816", "002352", "601006", "600009", "600115", "600029", "601872"]),
]


def initialize(context):
    set_benchmark("000300.XSHG")
    set_option("use_real_price", True)
    set_option("avoid_future_data", True)
    log.set_level("order", "error")
    set_order_cost(
        OrderCost(open_tax=0, close_tax=0.0005, open_commission=0.00025, close_commission=0.00025, min_commission=5),
        type="stock",
    )

    g.mode = MODE
    g.exit_mode = EXIT_MODE
    g.be_mode = BE_MODE
    g.enable_ambush = ENABLE_AMBUSH
    g.pos_meta = {}          # {jq_stock: {"etf": jq_etf, "entry": px, "stop": px, "be": px, "be_moved": bool, "half": bool, "ma20": px, "src": str}}
    g.pos_daily_pos_corr = {}  # {jq_stock: bool} 盘前预计算持仓股日线是否与 MA20 正相关
    g.ambush_orders = {}     # {jq_stock: {"etf": jq_etf, "trigger": px, "invalidate": px, "stop": px, "stop_pct": float}}
    g.trade_log = []         # [(dt_str, sec, entry_src, exit_reason, ret_pct, net_pnl)]
    g.watchlist = []         # [(jq_stock, jq_etf, etf_ret20, etf_ret60)]
    g.regime_bullish = False

    run_daily(pre_market_scan, time="09:20")
    if g.exit_mode == "intraday_climax":
        for t in CLIMAX_CHECK_TIMES:
            run_daily(intraday_climax_check, time=t)
    run_daily(tail_trade, time="14:50")


def _order_style(sec, px, is_buy):
    """为科创板 (688) 及全市场提供保护限价，避免聚宽报科创板市价单保护限价错误。"""
    if not sec.startswith("688"):
        return None
    lim = round(px * (1.02 if is_buy else 0.98), 2)
    try:
        cd = get_current_data()[sec]
        lim = min(lim, cd.high_limit) if is_buy else max(lim, cd.low_limit)
    except Exception:
        pass
    return LimitOrderStyle(max(lim, 0.01))


def _safe_history(sec, count):
    try:
        df = attribute_history(sec, count, "1d", ["open", "high", "low", "close", "volume"], skip_paused=True)
        if df is not None and len(df) >= 65 and not df["close"].isna().any():
            return df
    except Exception:
        pass
    return None


def _has_excessive_upper_wicks(df):
    recent = df.iloc[-20:]
    body_top = recent[["open", "close"]].max(axis=1)
    full_range = (recent["high"] - recent["low"]).clip(lower=1e-6)
    upper_share = (recent["high"] - body_top) / full_range
    amp = full_range / recent["low"].clip(lower=1e-6)
    return int(((upper_share > 0.65) & (amp > 0.06)).sum()) >= 4


def pre_market_scan(context):
    """09:20 盘前扫描行业 ETF Stage 2 + 60% 宽度，预挂盘中埋伏智能单，并预计算持仓股日线相关性与 MA20。"""
    g.watchlist = []
    g.ambush_orders = {}
    g.pos_daily_pos_corr = {}
    for sec in list(context.portfolio.positions.keys()):
        hdf = _safe_history(sec, 70)
        if hdf is None or len(hdf) < 30:
            continue
        c = hdf["close"]
        ma20_s = c.rolling(20).mean()
        if sec in g.pos_meta:
            g.pos_meta[sec]["ma20"] = float(ma20_s.iloc[-1])
        sub_c = c.iloc[-CLIMAX_CORR_DAYS:]
        sub_m = ma20_s.iloc[-CLIMAX_CORR_DAYS:]
        corr = float(sub_c.corr(sub_m)) if sub_m.notna().all() else 0.0
        ma_rising = float(sub_m.iloc[-1]) > float(sub_m.iloc[0])
        above_ma = int((sub_c.iloc[-3:] > sub_m.iloc[-3:]).sum()) >= 3
        g.pos_daily_pos_corr[sec] = (corr >= CLIMAX_CORR_MIN) and ma_rising and above_ma
    bench_bull = False
    for code, _ in CN_BENCHMARKS:
        df = _safe_history(jq_code(code), 65)
        if df is not None and df["close"].iloc[-1] > df["close"].iloc[-60:].mean():
            bench_bull = True

    qualified_sectors = []
    for etf_code, _, holdings in CN_SECTORS:
        j_etf = jq_code(etf_code)
        df = _safe_history(j_etf, 70)
        if df is None:
            continue
        c = df["close"]
        v = df["volume"]
        c_now = float(c.iloc[-1])
        ma60 = float(c.iloc[-60:].mean())
        ma60_prev5 = float(c.iloc[-65:-5].mean())
        ret20 = c_now / float(c.iloc[-21]) - 1.0
        ret60 = c_now / float(c.iloc[-61]) - 1.0

        vol_ma20 = float(v.iloc[-21:-1].mean())
        box_h20 = float(c.iloc[-21:-1].max())
        fresh_bo = c_now > ma60 and c_now >= box_h20 and float(v.iloc[-1]) >= 1.5 * vol_ma20
        is_stage2 = (c_now > ma60 and ma60 >= ma60_prev5 * 0.998 and ret20 > 0) or fresh_bo
        if not is_stage2:
            continue

        valid_h, bull_h = 0, 0
        h_dfs = {}
        for h in holdings:
            jh = jq_code(h)
            hdf = _safe_history(jh, 70)
            if hdf is None:
                continue
            valid_h += 1
            h_dfs[jh] = hdf
            hc = float(hdf["close"].iloc[-1])
            if hc > float(hdf["close"].iloc[-60:].mean()) or hc > float(hdf["close"].iloc[-20:].mean()):
                bull_h += 1

        breadth = (bull_h / valid_h) if valid_h > 0 else 0.0
        if breadth >= 0.60:
            score = 0.5 * ret20 + 0.5 * ret60
            qualified_sectors.append((score, j_etf, ret20, ret60, h_dfs))

    qualified_sectors.sort(key=lambda x: x[0], reverse=True)
    top_sectors = qualified_sectors[:4]
    g.regime_bullish = bench_bull or len(top_sectors) > 0
    if not g.regime_bullish:
        return

    seen = set()
    for _, j_etf, e_r20, e_r60, h_dfs in top_sectors:
        for jh, hdf in h_dfs.items():
            if jh in seen or _has_excessive_upper_wicks(hdf):
                continue
            c_now = float(hdf["close"].iloc[-1])
            r20 = c_now / float(hdf["close"].iloc[-21]) - 1.0
            r60 = c_now / float(hdf["close"].iloc[-61]) - 1.0
            is_leader = (r20 >= e_r20 - 0.02) and (r20 >= e_r20 or r60 >= e_r60)
            if is_leader:
                seen.add(jh)
                g.watchlist.append((jh, j_etf, e_r20, r20 - e_r20))
                # 盘前为贴近支撑位的缩量领涨股预挂盘中埋伏单 (仅 ENABLE_AMBUSH=True 时开启)
                if g.enable_ambush and jh not in context.portfolio.positions:
                    ma20 = float(hdf["close"].iloc[-20:].mean())
                    ma60 = float(hdf["close"].iloc[-60:].mean())
                    prior_low = float(hdf["low"].iloc[-30:-3].min())
                    vol_ma20 = float(hdf["volume"].iloc[-20:].mean())
                    near_ma20 = abs(c_now - ma20) / ma20 <= 0.035
                    near_low = abs(c_now - prior_low) / prior_low <= 0.035
                    if c_now > ma60 and (near_ma20 or near_low) and float(hdf["volume"].iloc[-1]) <= vol_ma20:
                        ref_sup = ma20 if near_ma20 else prior_low
                        ref_low = min(float(hdf["low"].iloc[-3:].min()), ref_sup)
                        trigger_px = round(ref_sup * 1.002, 2)
                        stop_px = round(ref_low * (1.0 - STOP_BUFFER), 2)
                        stop_pct = (trigger_px - stop_px) / trigger_px if trigger_px > 0 else 0.0
                        if 0 < stop_pct <= MAX_STOP_PCT:
                            g.ambush_orders[jh] = {
                                "etf": j_etf,
                                "trigger": trigger_px,
                                "invalidate": stop_px,
                                "stop": stop_px,
                                "stop_pct": stop_pct,
                                "ma20": ma20,
                            }

    g.watchlist.sort(key=lambda x: x[3], reverse=True)


def _execute_buy(context, sec, j_etf, entry_px, stop_px, stop_pct, ma20=0.0, src="PULLBACK"):
    total_val = context.portfolio.total_value
    sector_val = sum(
        p.value for s_code, p in context.portfolio.positions.items()
        if g.pos_meta.get(s_code, {}).get("etf") == j_etf
    )
    budget = min(context.portfolio.available_cash, max(0.0, total_val * MAX_SECTOR_PCT - sector_val))
    raw_amt = (total_val * RISK_PER_TRADE) / stop_pct
    target_amt = min(raw_amt, total_val * MAX_POS_PCT, budget)
    shares = int(target_amt // (entry_px * 100)) * 100
    min_shares = 200 if sec.startswith("688") else 100
    if shares < min_shares:
        return False
    order(sec, shares, _order_style(sec, entry_px, is_buy=True))
    g.pos_meta[sec] = {
        "etf": j_etf,
        "entry": entry_px,
        "stop": stop_px,
        "be": entry_px * (1.0 + stop_pct),
        "be_moved": False,
        "half": False,
        "ma20": ma20,
        "src": src,
    }
    return True


def _record_exit(context, sec, meta, reason, exit_px, shares):
    entry_px = meta.get("entry", exit_px)
    ret_pct = (exit_px / entry_px - 1.0) - 0.001 if entry_px > 0 else 0.0
    net_pnl = (exit_px - entry_px) * shares - (exit_px + entry_px) * shares * 0.0005
    dt_str = context.current_dt.strftime("%Y-%m") if hasattr(context, "current_dt") else "unknown"
    g.trade_log.append((dt_str, sec, meta.get("src", "UNK"), reason, ret_pct, net_pnl))


def handle_data(context, data):
    """盘中逐分钟执行预挂智能条件单 (硬止损 / 1R移保本 / 旧版高潮减半 / 埋伏触价买入)，纯内存 O(1) 对比。"""
    # 1. 持仓保护智能单: STOP_LOSS / MOVE_BE / (baseline) CLIMAX_HALF
    for sec, pos in list(context.portfolio.positions.items()):
        if pos.total_amount <= 0:
            g.pos_meta.pop(sec, None)
            continue
        meta = g.pos_meta.get(sec)
        if not meta:
            continue
        bar = data[sec]
        if bar is None or getattr(bar, "paused", False):
            continue
        px = float(bar.close)
        if px <= 0:
            continue

        can_sell = pos.closeable_amount > 0
        if can_sell and px <= meta["stop"]:
            sell_qty = pos.closeable_amount
            order_target(sec, 0, _order_style(sec, px, is_buy=False))
            _record_exit(context, sec, meta, "BE_STOP" if meta["be_moved"] else "INIT_STOP", px, sell_qty)
            g.pos_meta.pop(sec, None)
            continue

        if g.be_mode == "full_1r" and can_sell and px >= meta["be"]:
            sell_qty = pos.closeable_amount
            order_target(sec, 0, _order_style(sec, px, is_buy=False))
            _record_exit(context, sec, meta, "TP_1R_FULL", px, sell_qty)
            g.pos_meta.pop(sec, None)
            continue

        if g.be_mode == "half_1r" and can_sell and not meta["half"] and px >= meta["be"] and pos.closeable_amount >= 200:
            sell_amt = int((pos.closeable_amount // 100) // 2) * 100
            if sell_amt >= 100:
                order(sec, -sell_amt, _order_style(sec, px, is_buy=False))
                _record_exit(context, sec, meta, "TP_1R_HALF", px, sell_amt)
                meta["half"] = True

        if g.exit_mode == "baseline" and can_sell and not meta["half"] and meta.get("ma20", 0) > 0:
            if px >= meta["ma20"] * 1.20 and pos.closeable_amount >= 200:
                sell_amt = int((pos.closeable_amount // 100) // 2) * 100
                if sell_amt >= 100:
                    order(sec, -sell_amt, _order_style(sec, px, is_buy=False))
                    _record_exit(context, sec, meta, "CLIMAX_HALF", px, sell_amt)
                    meta["half"] = True

    # 2. 盘中埋伏买入智能单 (BUY_TRIGGER)
    if not g.regime_bullish or not g.ambush_orders:
        return
    for sec, o in list(g.ambush_orders.items()):
        if sec in context.portfolio.positions or len(context.portfolio.positions) >= MAX_POSITIONS:
            g.ambush_orders.pop(sec, None)
            continue
        bar = data[sec]
        if bar is None or getattr(bar, "paused", False):
            continue
        px = float(bar.close)
        if px <= 0:
            continue
        if px <= o["invalidate"]:
            g.ambush_orders.pop(sec, None)  # 跌破止损位自动撤单
            continue
        if px >= o["trigger"]:
            _execute_buy(context, sec, o["etf"], px, o["stop"], o["stop_pct"], ma20=o["ma20"], src="AMBUSH")
            g.ambush_orders.pop(sec, None)


def _check_entry_signal(sec, mode):
    df = get_bars(sec, count=65, unit="1d", fields=["open", "high", "low", "close", "volume"], include_now=True, df=True)
    if df is None or len(df) < 65:
        return None
    c, o, h, l, v = df["close"], df["open"], df["high"], df["low"], df["volume"]
    c_now, o_now = float(c.iloc[-1]), float(o.iloc[-1])
    c_prev, o_prev, h_prev = float(c.iloc[-2]), float(o.iloc[-2]), float(h.iloc[-2])
    ma20 = float(c.iloc[-20:].mean())
    ma60 = float(c.iloc[-60:].mean())

    # 通用 40 日箱体位置分位
    low40 = float(l.iloc[-40:].min())
    high40 = float(h.iloc[-40:].max())
    range_pos = (c_now - low40) / max(high40 - low40, 1e-6)

    if mode == "m30_volume_price":
        # 日线只看处于健康回调区 (-3% ~ -12%) 且在 MA60 之上
        high20 = float(h.iloc[-20:].max())
        drawdown = (c_now / high20) - 1.0
        if c_now <= ma60 or not (-0.12 <= drawdown <= -0.03):
            return None
        df30 = get_bars(sec, count=25, unit="30m", fields=["open", "high", "low", "close", "volume"], include_now=True, df=True)
        if df30 is None or len(df30) < 20:
            return None
        c30, o30, h30, l30, v30 = df30["close"], df30["open"], df30["high"], df30["low"], df30["volume"]
        # 缩量止跌 (前 3~5 根 30m 均量 <= 近 15 根均量 65%) + 当前 30m 放量反包 (>= 1.5x 均量且收过前 4 根高点)
        v_base = float(v30.iloc[-16:-1].mean())
        v_pull = float(v30.iloc[-5:-1].mean())
        v_now = float(v30.iloc[-1])
        prior_h = float(h30.iloc[-5:-1].max())
        c30_now, o30_now = float(c30.iloc[-1]), float(o30.iloc[-1])
        if v_base > 0 and (v_pull / v_base <= 0.65) and (v_now / v_base >= 1.5) and c30_now > o30_now and c30_now > prior_h:
            local_low = float(l30.iloc[-6:].min())
            return (c_now, local_low, "M30_VP")
        return None

    if mode == "range_filter" and range_pos > 0.60:
        return None

    is_bull = (c_now > o_now) and (c_now > c_prev)
    right_confirm = is_bull and (c_now > h_prev or c_now > max(o_prev, c_prev))
    max_v20 = float(v.iloc[-20:].max())
    min_v3 = float(v.iloc[-3:].min())
    vol_shrink = (min_v3 / max_v20) if max_v20 > 0 else 1.0

    # Wyckoff Spring
    prior_box_low = float(l.iloc[-30:-3].min())
    recent_2d_low = float(l.iloc[-2:].min())
    if c_now >= ma60 * 0.96 and (prior_box_low * 0.965 <= recent_2d_low <= prior_box_low * 1.008) and c_now > prior_box_low and is_bull:
        if _confirm_30m(sec):
            return (c_now, recent_2d_low, "SPRING")

    # Pullback to MA20
    recent_3d_low = float(l.iloc[-3:].min())
    had_impulse = float(h.iloc[-20:].max()) >= ma20 * 1.04
    touched_ma20 = (ma20 * 0.965 <= recent_3d_low <= ma20 * 1.025) and (c_now <= ma20 * 1.055)
    if c_now > ma60 and had_impulse and touched_ma20 and vol_shrink <= 0.55 and right_confirm:
        if _confirm_30m(sec):
            return (c_now, recent_3d_low, "PULLBACK")
    return None


def _confirm_30m(sec):
    """对齐线上 evaluate_30m_trigger: 30m 收阳、站上前一根收盘与 30m MA20、且量能 >= 前10根均量 0.90x。"""
    if not CONFIRM_30M:
        return True
    df30 = get_bars(sec, count=22, unit="30m", fields=["open", "close", "volume"], include_now=True, df=True)
    if df30 is None or len(df30) < 22:
        return False
    c30 = df30["close"].astype(float)
    o30 = df30["open"].astype(float)
    v30 = df30["volume"].astype(float)
    ma20_30 = float(c30.iloc[-20:].mean())
    v_ma10 = float(v30.iloc[-11:-1].mean())
    v_ratio = (float(v30.iloc[-1]) / v_ma10) if v_ma10 > 0 else 1.0
    return (float(c30.iloc[-1]) > float(o30.iloc[-1])) and (float(c30.iloc[-1]) > float(c30.iloc[-2])) and (float(c30.iloc[-1]) > ma20_30) and (v_ratio >= 0.90)


def _check_climax_on_bars(df, bars_per_day):
    """检查最新一根 30m/60m K线是否满足: 偏离均线 >= +2σ + 同槽位巨量 + 滞涨(上影>=30%或收阴)。"""
    need = max(25, bars_per_day * 5)
    if df is None or len(df) < need:
        return None
    c = df["close"].astype(float)
    o = df["open"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    v = df["volume"].astype(float)

    ma20 = float(c.iloc[-20:].mean())
    std20 = float(c.iloc[-20:].std(ddof=1))
    if std20 <= 1e-8:
        return None
    c_now, o_now, h_now, l_now, v_now = float(c.iloc[-1]), float(o.iloc[-1]), float(h.iloc[-1]), float(l.iloc[-1]), float(v.iloc[-1])
    z = (c_now - ma20) / std20
    if z < CLIMAX_Z_MIN:
        return None

    # 同时间槽位均量: 每隔 bars_per_day 向前取过去最多 10 个交易日同一时段成交量
    slot_vols = [float(v.iloc[-1 - k * bars_per_day]) for k in range(1, 11) if len(v) > 1 + k * bars_per_day]
    if len(slot_vols) < 3:
        return None
    slot_vma = float(np.mean(slot_vols))
    if slot_vma <= 0:
        return None
    vr = v_now / slot_vma
    if vr < CLIMAX_VR_MIN:
        return None

    rng = max(h_now - l_now, 1e-6)
    uwick = (h_now - max(o_now, c_now)) / rng
    is_stall = (uwick >= CLIMAX_UWICK_MIN) or (c_now < o_now)
    if not is_stall:
        return None
    return (c_now, z, vr, uwick)


def intraday_climax_check(context):
    """盘中 30m/60m 整点检测: 日线正相关持仓若出现巨量偏离+滞涨，立即清仓等待回归均线。"""
    if getattr(g, "exit_mode", "baseline") != "intraday_climax":
        return
    cur_hm = context.current_dt.strftime("%H:%M") if hasattr(context, "current_dt") else ""
    check_60m = cur_hm in CLIMAX_60M_TIMES

    for sec, pos in list(context.portfolio.positions.items()):
        if pos.closeable_amount <= 0:
            continue
        meta = g.pos_meta.get(sec)
        if not meta or not g.pos_daily_pos_corr.get(sec, False):
            continue

        # 仅在浮盈状态下触发高潮止盈 (亏损单交给硬止损)
        df30 = get_bars(sec, count=88, unit="30m", fields=["open", "high", "low", "close", "volume"], include_now=True, df=True)
        if df30 is None or len(df30) < 40:
            continue
        if float(df30["close"].iloc[-1]) <= meta["entry"]:
            continue

        hit = _check_climax_on_bars(df30, bars_per_day=8)
        hit_tf = "30m"
        if hit is None and check_60m:
            df60 = get_bars(sec, count=48, unit="60m", fields=["open", "high", "low", "close", "volume"], include_now=True, df=True)
            hit = _check_climax_on_bars(df60, bars_per_day=4)
            hit_tf = "60m"

        if hit is not None:
            px, z, vr, uwick = hit
            sell_qty = pos.closeable_amount
            order_target(sec, 0, _order_style(sec, px, is_buy=False))
            _record_exit(context, sec, meta, f"CLIMAX_{hit_tf.upper()}", px, sell_qty)
            g.pos_meta.pop(sec, None)
            getattr(log, "info", lambda *a: None)(
                f"[CLIMAX_EXIT {hit_tf}] {sec} @ {px:.2f} (cost={meta['entry']:.2f}, Z={z:.2f}σ, VR={vr:.2f}x, uwick={uwick:.0%})"
            )


def tail_trade(context):
    """14:50 尾盘统一管理持仓（止损/推保本/移动止盈）并执行新买点。"""
    # 1. 管理现有持仓
    for sec, pos in list(context.portfolio.positions.items()):
        if pos.total_amount <= 0:
            g.pos_meta.pop(sec, None)
            continue
        meta = g.pos_meta.get(sec)
        if not meta:
            continue

        df = get_bars(sec, count=25, unit="1d", fields=["close"], include_now=True, df=True)
        if df is None or len(df) < 20:
            continue
        c_now = float(df["close"].iloc[-1])
        ma20 = float(df["close"].iloc[-20:].mean())

        etf_df = get_bars(meta["etf"], count=65, unit="1d", fields=["close"], include_now=True, df=True)
        etf_broken = False
        if etf_df is not None and len(etf_df) >= 60:
            etf_broken = float(etf_df["close"].iloc[-1]) < float(etf_df["close"].iloc[-60:].mean())

        can_sell = pos.closeable_amount > 0
        ma20_break = c_now < ma20 * 0.99
        if can_sell and (c_now <= meta["stop"] or etf_broken or ma20_break):
            reason = ("BE_STOP" if meta["be_moved"] else "INIT_STOP") if c_now <= meta["stop"] else ("ETF_EXIT" if etf_broken else "MA20_EXIT")
            sell_qty = pos.closeable_amount
            order_target(sec, 0, _order_style(sec, c_now, is_buy=False))
            _record_exit(context, sec, meta, reason, c_now, sell_qty)
            g.pos_meta.pop(sec, None)
            continue

        if g.exit_mode == "baseline" and can_sell and not meta["half"] and c_now >= ma20 * 1.20 and pos.closeable_amount >= 200:
            sell_amt = int((pos.closeable_amount // 100) // 2) * 100
            if sell_amt >= 100:
                order(sec, -sell_amt, _order_style(sec, c_now, is_buy=False))
                _record_exit(context, sec, meta, "CLIMAX_HALF", c_now, sell_amt)
                meta["half"] = True

        # 仅当 BE_MODE == "be_1.5r" 时在尾盘确认达 1.5R 后移保本，默认 "off" 不设 1R 保本
        if g.be_mode == "be_1.5r" and not meta["be_moved"]:
            be_15 = meta["entry"] + 1.5 * (meta["be"] - meta["entry"])
            if c_now >= be_15:
                meta["stop"] = max(meta["stop"], meta["entry"])
                meta["be_moved"] = True

    if not g.regime_bullish:
        return

    # 2. 检查新开仓买点
    for sec, j_etf, _, _ in g.watchlist:
        if sec in context.portfolio.positions or len(context.portfolio.positions) >= MAX_POSITIONS:
            continue
        sig = _check_entry_signal(sec, g.mode)
        if sig is None:
            continue
        entry_px, local_low, entry_src = sig
        stop_px = local_low * (1.0 - STOP_BUFFER)
        stop_pct = (entry_px - stop_px) / entry_px if entry_px > 0 else 0.0
        if stop_pct <= 0 or stop_pct > MAX_STOP_PCT:
            continue
        _execute_buy(context, sec, j_etf, entry_px, stop_px, stop_pct, src=entry_src)


def on_strategy_end(context):
    """回测结束打印按入场来源、出场原因与月份拆解的归因汇总。"""
    logs = getattr(g, "trade_log", [])
    emit = getattr(log, "info", print)
    emit(f"========== 归因汇总 (MODE={g.mode}, EXIT={g.exit_mode}, 总平仓={len(logs)}笔) ==========")
    if not logs:
        return

    def _dump(title, key_idx, top_k=None):
        emit(f"--- {title} ---")
        groups = {}
        for row in logs:
            groups.setdefault(row[key_idx], []).append(row)
        ordered = sorted(groups.items(), key=lambda kv: sum(x[5] for x in kv[1]))
        if top_k:
            ordered = ordered[:top_k]
        for k, items in ordered:
            n = len(items)
            wins = sum(1 for x in items if x[5] > 0)
            avg_r = np.mean([x[4] for x in items]) * 100
            tot_pnl = sum(x[5] for x in items)
            emit(f"  {k:<12} | {n:>3}笔 | 胜率 {wins/n:>5.1%} | 均收益 {avg_r:>+6.2f}% | 总盈亏 {tot_pnl:>+10,.0f}")

    _dump("按入场来源", 2)
    _dump("按出场原因", 3)
    _dump("最差6个月份", 0, top_k=6)
