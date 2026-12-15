import argparse
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from etf_pullback.data import (
    fetch_cn_30m_batch,
    fetch_cn_batch,
    fetch_intraday_series,
    fetch_live_prices,
    fetch_us_30m_batch,
    fetch_us_batch,
)
from etf_pullback.decision import (
    DecisionRecord,
    PortfolioState,
    SmartOrder,
    load_orders,
    load_recent_decisions,
    process_intraday_orders,
    render_journal_markdown,
    run_decision_cycle,
    sync_smart_orders,
)
from etf_pullback.strategy import (
    SectorEval,
    StockSignal,
    check_intraday_climax,
    evaluate_30m_trigger,
    evaluate_etf,
    evaluate_stock_in_sector,
    select_top_sectors,
)
from etf_pullback.universe import CN_BENCHMARKS, CN_SECTORS, US_BENCHMARKS, US_SECTORS, SectorETF


@dataclass
class MarketScanResult:
    market: str
    as_of_date: str
    capital: float
    currency: str
    regime_bullish: bool
    benchmarks: list[tuple[str, str, float, float, bool]]  # code, name, close, ma60, above_ma60
    all_sectors: list[SectorEval]
    top_sectors: list[SectorEval]
    buy_signals: list[StockSignal]
    watch_signals: list[StockSignal]
    quotes: dict[str, Any] = field(default_factory=dict, repr=False)


def run_market_scan(market: str, capital: float | None = None, top_n: int = 4) -> MarketScanResult:
    mkt = market.upper()
    if mkt == "CN":
        benchmarks_cfg = CN_BENCHMARKS
        sectors_cfg: tuple[SectorETF, ...] = CN_SECTORS
        cap = capital if capital is not None else 500_000.0
        currency = "¥"
        lot_size = 100
        etf_codes = {c for c, _ in benchmarks_cfg} | {s.code for s in sectors_cfg}
        stock_codes = [hc for s in sectors_cfg for hc, _ in s.holdings]
        dfs = fetch_cn_batch(list(etf_codes) + stock_codes, etf_codes=etf_codes)
    elif mkt == "US":
        benchmarks_cfg = US_BENCHMARKS
        sectors_cfg = US_SECTORS
        cap = capital if capital is not None else 100_000.0
        currency = "$"
        lot_size = 1
        all_tickers = [c for c, _ in benchmarks_cfg] + [s.code for s in sectors_cfg] + [
            hc for s in sectors_cfg for hc, _ in s.holdings
        ]
        dfs = fetch_us_batch(all_tickers)
    else:
        raise ValueError(f"Unsupported market: {market}")

    as_of = datetime.now().strftime("%Y-%m-%d")
    benchmarks: list[tuple[str, str, float, float, bool]] = []
    for b_code, b_name in benchmarks_cfg:
        bdf = dfs.get(b_code)
        if bdf is None or len(bdf) < 60:
            continue
        as_of = str(bdf["date"].iloc[-1])
        c_now = float(bdf["close"].iloc[-1])
        ma60 = float(bdf["close"].iloc[-60:].mean())
        benchmarks.append((b_code, b_name, c_now, ma60, c_now > ma60))

    sector_evals: list[SectorEval] = []
    for s in sectors_cfg:
        sdf = dfs.get(s.code)
        h_dfs = {hc: dfs[hc] for hc, _ in s.holdings if hc in dfs}
        ev = evaluate_etf(s.code, s.name, sdf, h_dfs)
        if ev is not None:
            sector_evals.append(ev)

    sector_evals.sort(key=lambda x: x.momentum_score, reverse=True)
    top_sectors = select_top_sectors(sector_evals, top_n=top_n)
    regime_bullish = any(b[4] for b in benchmarks) or len(top_sectors) > 0

    buy_signals: list[StockSignal] = []
    watch_signals: list[StockSignal] = []
    seen_stocks: set[str] = set()

    if regime_bullish:
        for sec in top_sectors:
            sec_cfg = next(s for s in sectors_cfg if s.code == sec.code)
            for hc, hname in sec_cfg.holdings:
                if hc in seen_stocks:
                    continue
                sig = evaluate_stock_in_sector(
                    hc, hname, dfs.get(hc), sec, capital=cap, lot_size=lot_size
                )
                if sig is None:
                    continue
                seen_stocks.add(hc)
                if sig.signal_type in ("PULLBACK_BUY", "SPRING_BUY"):
                    buy_signals.append(sig)
                else:
                    watch_signals.append(sig)

    buy_signals.sort(key=lambda s: s.rs_vs_etf_20d, reverse=True)
    watch_signals.sort(key=lambda s: s.rs_vs_etf_20d, reverse=True)

    # Enrich actionable & watchlist candidates with 30-minute confirmation window
    target_codes = [s.code for s in buy_signals + watch_signals]
    if target_codes:
        bars_30m = fetch_cn_30m_batch(target_codes) if mkt == "CN" else fetch_us_30m_batch(target_codes)
        buy_signals = [replace(s, m30=evaluate_30m_trigger(bars_30m.get(s.code))) for s in buy_signals]
        watch_signals = [replace(s, m30=evaluate_30m_trigger(bars_30m.get(s.code))) for s in watch_signals]

    return MarketScanResult(
        market=mkt,
        as_of_date=as_of,
        capital=cap,
        currency=currency,
        regime_bullish=regime_bullish,
        benchmarks=benchmarks,
        all_sectors=sector_evals,
        top_sectors=top_sectors,
        buy_signals=buy_signals,
        watch_signals=watch_signals,
        quotes=dfs,
    )


def render_markdown(res: MarketScanResult) -> str:
    mkt_label = "A 股 (CN)" if res.market == "CN" else "美股 (US)"
    cur = res.currency
    lines = [
        f"# {mkt_label} ETF 顺势定位 + 个股回踩低吸日报 ({res.as_of_date})",
        "",
        f"> 测算总资金：`{cur}{res.capital:,.0f}` | 单笔最大本金风险：`1.5% ({cur}{res.capital * 0.015:,.0f})` | 个股安全阀：`50%` (无行业/只数限制)",
        "",
        "## 1. 大盘宽基绝对动量开关",
        "",
        "| 代码 | 名称 | 最新收盘 | MA60 | 状态 |",
        "| :--- | :--- | ---: | ---: | :--- |",
    ]
    for code, name, close, ma60, ok in res.benchmarks:
        status = "🟢 多头 (>MA60)" if ok else "🔴 弱势 (<MA60)"
        lines.append(f"| `{code}` | {name} | {close:.3f} | {ma60:.3f} | {status} |")

    if not res.regime_bullish:
        lines.extend([
            "",
            "⚠️ **熔断保护触发**：所有宽基与行业 ETF 均未进入多头第二阶段，建议空仓或持有短债/货币 ETF 休息。",
        ])
        return "\n".join(lines)

    lines.extend([
        "",
        f"## 2. 主战场行业 ETF（Stage 2 + 宽度 ≥60% + 动量 Top {len(res.top_sectors)}）",
        "",
        "| 排名 | 代码 | 行业 ETF | 收盘 | MA60 | 20日涨幅 | 60日涨幅 | 板块宽度 | 入选状态 |",
        "| :---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
    ])
    top_codes = {s.code for s in res.top_sectors}
    for idx, s in enumerate(res.all_sectors[:10], start=1):
        tag = "✅ **主战场**" if s.code in top_codes else ("⚪ 候选" if s.qualified else "✖ 过滤")
        lines.append(
            f"| {idx} | `{s.code}` | {s.name} | {s.close:.3f} | {s.ma60:.3f} | "
            f"{s.ret_20d:+.1%} | {s.ret_60d:+.1%} | {s.breadth_ratio:.0%} | {tag} |"
        )

    lines.extend([
        "",
        "## 3. 今日右侧确认低吸买点（尾盘 14:45 信号）",
        "",
    ])
    if not res.buy_signals:
        lines.append("_今日主战场龙头暂无触发「缩量回踩止跌阳线」或「威科夫弹簧收回」的右侧买点（拒绝追高，继续等待回落）。_")
    else:
        lines.extend([
            "| 代码 | 名称 | 所属主线 | 买点类型 | 现价 | 硬止损价 | 止损宽 | 1R保本推线 | 建议股数 | 建议仓位 |",
            "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for sig in res.buy_signals:
            p = sig.position
            stype = "回踩次低点 (Pullback)" if sig.signal_type == "PULLBACK_BUY" else "威科夫弹簧 (Spring)"
            lines.append(
                f"| `{sig.code}` | **{sig.name}** | {sig.etf_name} | {stype} | "
                f"{sig.close:.2f} | {p.stop_price:.2f} | {p.stop_pct:.1%} | {p.breakeven_price:.2f} | "
                f"{p.shares:,} | {cur}{p.amount:,.0f} ({p.weight_pct:.0%}) |"
            )

    lines.extend([
        "",
        "## 4. 接近支撑观察池（设到价提醒，等右侧阳线再动手）",
        "",
    ])
    if not res.watch_signals:
        lines.append("_暂无贴近 MA20 或前低 3.5% 以内的缩量领涨股。_")
    else:
        lines.extend([
            "| 代码 | 名称 | 所属主线 | 现价 | 关键支撑位 | 20日超额RS | 量能萎缩比 | 30m观察窗口 | 预估止损宽 | 备注 |",
            "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- | ---: | :--- |",
        ])
        for sig in res.watch_signals:
            p = sig.position
            m30_txt = sig.m30.note if sig.m30 else "-"
            lines.append(
                f"| `{sig.code}` | {sig.name} | {sig.etf_name} | {sig.close:.2f} | "
                f"{sig.support_level:.2f} | {sig.rs_vs_etf_20d:+.1%} | {sig.vol_shrink_ratio:.0%} | "
                f"{m30_txt} | {p.stop_pct:.1%} | 等待尾盘止跌阳线 ({p.note}) |"
            )

    lines.append("")
    return "\n".join(lines)


def _df_to_bars(df: Any, limit: int = 90, date_prefix: str | None = None) -> list[dict[str, Any]]:
    if df is None or len(df) == 0:
        return []
    sub = df.copy()
    sub["ma20"] = sub["close"].rolling(20).mean()
    sub["ma60"] = sub["close"].rolling(60).mean()
    if date_prefix:
        sub = sub[sub["date"].astype(str).str.startswith(date_prefix)]
    else:
        sub = sub.iloc[-limit:]
    bars: list[dict[str, Any]] = []
    for _, r in sub.iterrows():
        bars.append({
            "date": str(r["date"]),
            "open": round(float(r["open"]), 4),
            "high": round(float(r["high"]), 4),
            "low": round(float(r["low"]), 4),
            "close": round(float(r["close"]), 4),
            "volume": float(r["volume"]),
            "ma20": round(float(r["ma20"]), 4) if r["ma20"] == r["ma20"] else None,
            "ma60": round(float(r["ma60"]), 4) if r["ma60"] == r["ma60"] else None,
        })
    return bars


def build_kline_drill_payload(
    market: str,
    code: str,
    date_str: str,
    intraday_cache: dict[tuple[str, str, int], tuple[float, Any]] | None = None,
    fetcher: Any = fetch_intraday_series,
) -> dict[str, Any]:
    """Return 30m and 60m bars for a single trading day with continuous rolling MAs."""
    mkt = market.upper()
    day = date_str[:10]
    now = time.time()
    out: dict[str, Any] = {"market": mkt, "code": code, "date": day, "m30": [], "m60": []}
    for scale, key in ((30, "m30"), (60, "m60")):
        ckey = (mkt, code, scale)
        df = None
        if intraday_cache is not None and ckey in intraday_cache:
            ts, cached_df = intraday_cache[ckey]
            if now - ts < 600:
                df = cached_df
        if df is None:
            df = fetcher(mkt, code, scale=scale)
            if intraday_cache is not None:
                intraday_cache[ckey] = (now, df)
        out[key] = _df_to_bars(df, date_prefix=day)
    return out


def build_stock_detail_payload(
    res: MarketScanResult,
    code: str,
    state: PortfolioState | None = None,
    decisions: list[DecisionRecord] | None = None,
    fetch_30m: bool = True,
) -> dict[str, Any]:
    """Assemble OHLCV, MAs, price levels, checklist, and per-stock trade markers for the Inspector drawer."""
    sig = next((s for s in res.buy_signals + res.watch_signals if s.code == code), None)
    pos = next((p for p in (state.positions if state else []) if p.code == code), None)
    stock_recs = [r for r in (decisions or []) if r.code == code]

    name = sig.name if sig else (pos.name if pos else (stock_recs[0].name if stock_recs else code))
    etf_name = sig.etf_name if sig else (pos.etf_name if pos else "")
    etf_code = sig.etf_code if sig else (pos.etf_code if pos else "")
    sector = next((s for s in res.all_sectors if s.code == etf_code), None)

    daily_bars = _df_to_bars(res.quotes.get(code), limit=90)
    m30_bars: list[dict[str, Any]] = []
    if fetch_30m:
        raw_30m = fetch_cn_30m_batch([code]) if res.market == "CN" else fetch_us_30m_batch([code])
        m30_bars = _df_to_bars(raw_30m.get(code), limit=50)

    levels: dict[str, float | None] = {
        "entry": pos.entry_price if pos else (sig.close if sig and sig.signal_type != "WATCH_NEAR_SUPPORT" else None),
        "support": sig.support_level if sig else None,
        "stop": pos.current_stop if pos else (sig.position.stop_price if sig and sig.position.valid else None),
        "breakeven": pos.breakeven_price if pos else (sig.position.breakeven_price if sig and sig.position.valid else None),
    }

    checklist: list[dict[str, Any]] = []
    if sector is not None:
        checklist.append({"label": f"主线 {sector.name} Stage 2", "ok": sector.is_stage2, "detail": f"20D {sector.ret_20d:+.1%}"})
        checklist.append({"label": "板块宽度 >= 60%", "ok": sector.breadth_ratio >= 0.60, "detail": f"{sector.breadth_ratio:.0%}"})
    if sig is not None:
        checklist.append({"label": "O'Neil RS 领涨", "ok": sig.rs_vs_etf_20d >= -0.02, "detail": f"{sig.rs_vs_etf_20d:+.1%} vs ETF"})
        checklist.append({"label": "回调缩量 <= 55%", "ok": sig.vol_shrink_ratio <= 0.55, "detail": f"{sig.vol_shrink_ratio:.0%}"})
        checklist.append({"label": "止损宽 <= 7%", "ok": sig.position.valid, "detail": f"{sig.position.stop_pct:.1%}"})
        if sig.m30 is not None:
            checklist.append({"label": "30min 站上 MA20", "ok": sig.m30.ready, "detail": sig.m30.note})

    markers = [
        {
            "date": r.date,
            "action": r.action,
            "price": r.price,
            "shares": r.shares,
            "kind": "buy" if r.action == "BUY" else ("sell" if r.action.startswith("SELL") else "info"),
        }
        for r in stock_recs
        if r.action == "BUY" or r.action.startswith("SELL")
    ]

    return {
        "market": res.market,
        "currency": res.currency,
        "code": code,
        "name": name,
        "etf_code": etf_code,
        "etf_name": etf_name,
        "signal_type": sig.signal_type if sig else ("HELD" if pos else "LOG_ONLY"),
        "levels": levels,
        "checklist": checklist,
        "markers": markers,
        "decisions": [asdict(r) for r in stock_recs],
        "daily": daily_bars,
        "m30": m30_bars,
    }


def _render_smart_orders_block(market: str, orders: list[SmartOrder]) -> str:
    if not orders:
        return ""
    tag_map = {
        "STOP_LOSS": ("neg", "自动止损"),
        "MOVE_BE": ("muted", "自动保本"),
        "CLIMAX_HALF": ("pos", "高潮减半"),
        "BUY_TRIGGER": ("pos", "埋伏买入"),
    }
    status_map = {
        "ACTIVE": ("pos", "监控中"),
        "FILLED": ("muted", "已成交"),
        "CANCELLED": ("dim", "已撤单"),
    }
    active_cnt = sum(1 for o in orders if o.status == "ACTIVE")
    rows = []
    for o in orders[:20]:
        cls, label = tag_map.get(o.category, ("muted", o.category))
        st_cls, st_label = status_map.get(o.status, ("muted", o.status))
        inv_txt = f" (破 {o.invalidate_price:.2f} 撤)" if o.invalidate_price else ""
        rows.append(
            f"""<tr class="clickable-row" data-market="{market}" data-code="{html.escape(o.code)}">
              <td class="mono dim small">{html.escape(o.updated_at)}</td>
              <td class="mono {cls}">{label}</td>
              <td><span class="strong">{html.escape(o.name)}</span> <span class="mono dim">{html.escape(o.code)}</span></td>
              <td class="mono small">{o.trigger_op} {o.trigger_price:.2f}{inv_txt}</td>
              <td class="mono num">{o.shares:,}</td>
              <td class="mono small {st_cls}">{st_label}</td>
              <td class="small muted">{html.escape(o.note)}</td>
            </tr>"""
        )
    return f"""<details class="band" data-key="{market}-orders" open>
      <summary class="block-title"><span>3. 自动托管智能策略单（盘中触价自动成交）</span><span class="mono dim small">{active_cnt} ACTIVE · {len(orders)} TOTAL</span></summary>
      <div class="band-body"><table>
        <thead><tr><th>日期</th><th>类型</th><th>标的</th><th>触发条件</th><th class="num">股数</th><th>状态</th><th>执行逻辑</th></tr></thead>
        <tbody>{"".join(rows)}</tbody>
      </table></div>
    </details>"""


def _render_ledger_block(market: str, state: PortfolioState | None, recent: list[DecisionRecord]) -> str:
    if state is None:
        return ""
    cur = state.currency
    unrealized = sum(p.unrealized_pnl for p in state.positions)
    cost_basis = sum(p.entry_price * p.shares for p in state.positions)
    unrealized_pct = (unrealized / cost_basis) if cost_basis > 0 else 0.0
    total_ret = (state.total_equity / state.initial_capital - 1.0) if state.initial_capital > 0 else 0.0
    eq_cls = "pos" if state.total_equity >= state.initial_capital else "neg"
    un_cls = "pos" if unrealized >= 0 else "neg"
    re_cls = "pos" if state.realized_pnl >= 0 else "neg"

    if not state.positions:
        pos_html = '<div class="empty-note">当前无自动持仓。</div>'
    else:
        prows = []
        for p in state.positions:
            px = p.last_price if p.last_price > 0 else p.entry_price
            p_cls = "pos" if p.unrealized_pnl > 0 else ("neg" if p.unrealized_pnl < 0 else "muted")
            be_txt = "已保本" if p.breakeven_moved else f"{p.breakeven_price:.2f}"
            prows.append(
                f"""<tr class="clickable-row" data-market="{market}" data-code="{html.escape(p.code)}">
                  <td><span class="strong">{html.escape(p.name)}</span> <span class="mono dim">{html.escape(p.code)}</span> <span class="dim small">· {html.escape(p.etf_name)}</span></td>
                  <td class="mono num muted">{p.entry_price:.2f}</td>
                  <td class="mono num {p_cls}">{px:.2f}</td>
                  <td class="mono num">{p.shares:,}</td>
                  <td class="mono num neg">{p.current_stop:.2f}</td>
                  <td class="mono num muted">{be_txt}</td>
                  <td class="mono num {p_cls}">{cur}{p.unrealized_pnl:+,.0f} <span class="small">({p.unrealized_pnl_pct:+.1%})</span></td>
                </tr>"""
            )
        pos_html = f"""<table>
          <thead><tr><th>持仓标的</th><th class="num">成本价</th><th class="num">最新价</th><th class="num">股数</th><th class="num">当前止损</th><th class="num">1R触发</th><th class="num">浮盈 (对比最新价)</th></tr></thead>
          <tbody>{"".join(prows)}</tbody>
        </table>"""

    if not recent:
        log_html = '<div class="empty-note">暂无自动决策记录。</div>'
    else:
        lrows = []
        for r in recent[:12]:
            act_cls = "pos" if r.action == "BUY" else ("neg" if r.action.startswith("SELL") else "muted")
            pnl_txt = f"{cur}{r.pnl:+,.0f}" if r.pnl != 0 else "-"
            pnl_cls = "pos" if r.pnl > 0 else ("neg" if r.pnl < 0 else "dim")
            lrows.append(
                f"""<tr class="clickable-row" data-market="{market}" data-code="{html.escape(r.code)}">
                  <td class="mono dim small">{html.escape(r.date)}</td>
                  <td class="mono {act_cls}">{html.escape(r.action)}</td>
                  <td><span class="strong">{html.escape(r.name)}</span> <span class="mono dim">{html.escape(r.code)}</span></td>
                  <td class="mono num">{r.price:.2f}</td>
                  <td class="mono num">{r.shares:,}</td>
                  <td class="mono num {pnl_cls}">{pnl_txt}</td>
                  <td class="small muted">{html.escape(r.reason)}</td>
                </tr>"""
            )
        log_html = f"""<table>
          <thead><tr><th>日期</th><th>动作</th><th>标的</th><th class="num">成交价</th><th class="num">股数</th><th class="num">盈亏</th><th>决策依据</th></tr></thead>
          <tbody>{"".join(lrows)}</tbody>
        </table>"""

    return f"""<details class="band ledger-wrap" data-key="{market}-ledger" open>
      <summary class="block-title">
        <span>4. 自动决策账本与操作流水</span>
        <span class="mono small">EQUITY <span class="{eq_cls}">{cur}{state.total_equity:,.0f} ({total_ret:+.1%})</span> · CASH {cur}{state.cash:,.0f} · REALIZED <span class="{re_cls}">{cur}{state.realized_pnl:+,.0f}</span> · UNREALIZED <span class="{un_cls}">{cur}{unrealized:+,.0f} ({unrealized_pct:+.1%})</span></span>
      </summary>
      <div class="band-body ledger-grid">
        <div>{pos_html}</div>
        <div>{log_html}</div>
      </div>
    </details>"""


def _render_market_section(
    res: MarketScanResult,
    state: PortfolioState | None = None,
    recent_decisions: list[DecisionRecord] | None = None,
    orders: list[SmartOrder] | None = None,
) -> str:
    mkt_label = "A-Share (CN)" if res.market == "CN" else "US Equities (US)"
    cur = res.currency

    bench_items = []
    for code, name, close, ma60, ok in res.benchmarks:
        diff_pct = (close / ma60 - 1.0) if ma60 else 0.0
        dot_cls = "dot-pos" if ok else "dot-neg"
        bench_items.append(
            f"""<div class="ticker-item">
              <div class="ticker-name"><span class="dot {dot_cls}"></span>{html.escape(name)} <span class="mono dim">{html.escape(code)}</span></div>
              <div class="ticker-nums mono"><span>{close:.3f}</span><span class="dim">MA60 {ma60:.3f} ({diff_pct:+.1%})</span></div>
            </div>"""
        )

    if not res.regime_bullish:
        return f"""<section class="market-sec">
          <div class="sec-bar">
            <h2>{mkt_label} <span class="mono dim">{res.as_of_date}</span></h2>
            <span class="mono neg">REGIME OFF · 全市场弱势，建议空仓或短债休息</span>
          </div>
          <div class="ticker-strip">{"".join(bench_items)}</div>
        </section>"""

    top_codes = {s.code for s in res.top_sectors}
    top_cards = []
    for idx, s in enumerate(res.top_sectors, start=1):
        r20_cls = "pos" if s.ret_20d >= 0 else "neg"
        r60_cls = "pos" if s.ret_60d >= 0 else "neg"
        br_pct = min(max(int(round(s.breadth_ratio * 100)), 0), 100)
        top_cards.append(
            f"""<div class="sector-cell">
              <div class="sector-top">
                <span class="strong">{html.escape(s.name)} <span class="mono dim">{html.escape(s.code)}</span></span>
                <span class="mono small pos">#{idx:02d} ACTIVE</span>
              </div>
              <div class="sector-bot mono small">
                <span class="{r20_cls}">20D {s.ret_20d:+.1%}</span>
                <span class="{r60_cls}">60D {s.ret_60d:+.1%}</span>
                <span class="dim"><span class="br-line"><span style="width:{br_pct}%"></span></span>{br_pct}%</span>
              </div>
            </div>"""
        )

    other_rows = []
    for idx, s in enumerate(res.all_sectors, start=1):
        if s.code in top_codes:
            continue
        r20_cls = "pos" if s.ret_20d >= 0 else "neg"
        r60_cls = "pos" if s.ret_60d >= 0 else "neg"
        br_pct = min(max(int(round(s.breadth_ratio * 100)), 0), 100)
        status_txt = '<span class="muted">CAND</span>' if s.qualified else '<span class="dim">SKIP</span>'
        other_rows.append(
            f"""<tr>
              <td class="mono dim">{idx:02d}</td>
              <td><span class="strong">{html.escape(s.name)}</span> <span class="mono dim">{html.escape(s.code)}</span></td>
              <td class="mono num {r20_cls}">{s.ret_20d:+.1%}</td>
              <td class="mono num {r60_cls}">{s.ret_60d:+.1%}</td>
              <td class="mono num">{br_pct}%</td>
              <td class="mono num">{status_txt}</td>
            </tr>"""
        )

    if not res.buy_signals:
        buy_html = '<div class="empty-note">暂无触发「缩量回踩止跌阳线」或「威科夫弹簧收回」的右侧买点。</div>'
    else:
        rows = []
        for sig in res.buy_signals:
            p = sig.position
            stype = "Pullback" if sig.signal_type == "PULLBACK_BUY" else "Spring"
            m30_note = f" · {sig.m30.note}" if sig.m30 else ""
            rows.append(
                f"""<div class="signal-row clickable-row" data-market="{res.market}" data-code="{html.escape(sig.code)}">
                  <div class="sig-id">
                    <div class="strong">{html.escape(sig.name)} <span class="mono dim">{html.escape(sig.code)}</span></div>
                    <div class="dim small">{html.escape(sig.etf_name)} · {stype} · RS {sig.rs_vs_etf_20d:+.1%}{html.escape(m30_note)}</div>
                  </div>
                  <div class="sig-metric mono"><span class="label">ENTRY</span><span>{cur}{sig.close:.2f}</span></div>
                  <div class="sig-metric mono"><span class="label">STOP</span><span class="neg">{p.stop_price:.2f} (-{p.stop_pct:.1%})</span></div>
                  <div class="sig-metric mono"><span class="label">1R BE</span><span>{p.breakeven_price:.2f}</span></div>
                  <div class="sig-metric mono right"><span class="label">SIZE</span><span class="pos">{p.shares:,} 股 · {cur}{p.amount:,.0f} ({p.weight_pct:.0%})</span></div>
                </div>"""
            )
        buy_html = f'<div class="signal-list">{"".join(rows)}</div>'

    if not res.watch_signals:
        watch_html = '<div class="empty-note">暂无贴近 MA20 或前低 3.5% 以内的缩量领涨股。</div>'
    else:
        wrows = []
        for sig in res.watch_signals:
            p = sig.position
            rs_cls = "pos" if sig.rs_vs_etf_20d >= 0 else "neg"
            stp_cls = "neg" if not p.valid else ""
            m30_cls = "pos" if (sig.m30 and sig.m30.ready) else "muted"
            m30_txt = sig.m30.note if sig.m30 else "-"
            wrows.append(
                f"""<tr class="clickable-row" data-market="{res.market}" data-code="{html.escape(sig.code)}">
                  <td><span class="strong">{html.escape(sig.name)}</span> <span class="mono dim">{html.escape(sig.code)}</span> <span class="dim small">· {html.escape(sig.etf_name)}</span></td>
                  <td class="mono num">{sig.close:.2f}</td>
                  <td class="mono num">{sig.support_level:.2f}</td>
                  <td class="mono num {rs_cls}">{sig.rs_vs_etf_20d:+.1%}</td>
                  <td class="mono num muted">{sig.vol_shrink_ratio:.0%}</td>
                  <td class="mono small {m30_cls}">{html.escape(m30_txt)}</td>
                  <td class="mono num {stp_cls}">{p.stop_pct:.1%}</td>
                  <td class="small {stp_cls or 'muted'}">{html.escape(p.note)}</td>
                </tr>"""
            )
        watch_html = f"""<table>
          <thead><tr><th>标的 / 主线</th><th class="num">现价</th><th class="num">支撑</th><th class="num">20D RS</th><th class="num">缩量比</th><th>30M 窗口</th><th class="num">止损宽</th><th>风控备注</th></tr></thead>
          <tbody>{"".join(wrows)}</tbody>
        </table>"""

    return f"""<section class="market-sec">
      <div class="sec-bar">
        <h2>{mkt_label} <span class="mono dim">{res.as_of_date}</span></h2>
        <span class="mono dim small">CAPITAL {cur}{res.capital:,.0f} · RISK 1.0% ({cur}{res.capital * 0.01:,.0f}) · MAX 20%</span>
      </div>
      <div class="ticker-strip">{"".join(bench_items)}</div>
      <details class="band" data-key="{res.market}-sectors" open>
        <summary class="block-title"><span>1. 主战场行业 ETF（Stage 2 · 宽度 ≥60%）</span><span class="mono dim small">TOP {len(res.top_sectors)} SECTORS</span></summary>
        <div class="band-body">
        <div class="sector-grid">{"".join(top_cards)}</div>
        <details class="all-sectors">
          <summary class="mono small dim">展开其余 {len(other_rows)} 个行业 ETF 动量排序</summary>
          <table>
            <thead><tr><th>#</th><th>行业 ETF</th><th class="num">20D</th><th class="num">60D</th><th class="num">宽度</th><th class="num">状态</th></tr></thead>
            <tbody>{"".join(other_rows)}</tbody>
          </table>
        </details>
        </div>
      </details>
      <details class="band" data-key="{res.market}-exec" open>
        <summary class="block-title"><span>2. 交易执行区（点击任意标的查看 K 线与买卖点）</span><span class="mono dim small">{len(res.buy_signals)} BUY · {len(res.watch_signals)} WATCHING</span></summary>
        <div class="band-body">
        {buy_html}
        <div class="watch-wrap">{watch_html}</div>
        </div>
      </details>
      {_render_smart_orders_block(res.market, orders or [])}
      {_render_ledger_block(res.market, state, recent_decisions or [])}
    </section>"""


def render_dashboard_html(
    results: list[MarketScanResult],
    active_market: str = "CN",
    ledgers: dict[str, tuple[PortfolioState, list[DecisionRecord], list[SmartOrder]]] | None = None,
) -> str:
    ledger_map = ledgers or {}
    sections_html = "".join(
        _render_market_section(
            r,
            state=ledger_map.get(r.market, (None, [], []))[0],
            recent_decisions=ledger_map.get(r.market, (None, [], []))[1],
            orders=ledger_map.get(r.market, (None, [], []))[2],
        )
        for r in results
    )
    as_of = results[0].as_of_date if results else datetime.now().strftime("%Y-%m-%d")
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ETF Pullback Scanner</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet">
<style>
  :root {{ --bg:#0c0d10; --panel:#111318; --line:#20232b; --line-hi:#313643; --text:#eceef2; --muted:#8a919e; --dim:#575e6b; --pos:#22c55e; --neg:#ef4444; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:'Inter',-apple-system,BlinkMacSystemFont,sans-serif; font-size:13px; line-height:1.45; -webkit-font-smoothing:antialiased; }}
  .mono {{ font-family:'JetBrains Mono',ui-monospace,monospace; font-variant-numeric:tabular-nums; }}
  .dim {{ color:var(--dim); }} .muted {{ color:var(--muted); }} .pos {{ color:var(--pos); }} .neg {{ color:var(--neg); }} .strong {{ font-weight:600; }} .small {{ font-size:11px; }}
  .wrap {{ max-width:1420px; margin:0 auto; padding:18px 24px 48px; }}
  .hdr {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:12px; padding-bottom:14px; border-bottom:1px solid var(--line); margin-bottom:22px; }}
  .hdr-title {{ font-size:15px; font-weight:600; letter-spacing:-.01em; }}
  .hdr-actions {{ display:flex; align-items:center; gap:16px; }}
  .nav {{ display:flex; gap:4px; }}
  .nav a {{ text-decoration:none; color:var(--muted); padding:5px 10px; font-size:12px; border-bottom:2px solid transparent; }}
  .nav a.active {{ color:var(--text); border-bottom-color:var(--text); font-weight:500; }}
  .rescan {{ text-decoration:none; color:var(--text); border:1px solid var(--line-hi); padding:5px 12px; font-size:12px; border-radius:4px; background:var(--panel); }}
  .rescan:hover {{ border-color:var(--muted); }}
  .market-sec {{ margin-bottom:36px; }}
  .sec-bar {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:baseline; gap:8px; margin-bottom:10px; }}
  .sec-bar h2 {{ margin:0; font-size:14px; font-weight:600; text-transform:uppercase; letter-spacing:.04em; }}
  .ticker-strip {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); border-top:1px solid var(--line); border-bottom:1px solid var(--line); margin-bottom:20px; }}
  .ticker-item {{ display:flex; justify-content:space-between; align-items:center; padding:9px 12px; border-right:1px solid var(--line); }}
  .ticker-item:last-child {{ border-right:none; }}
  .ticker-name {{ display:flex; align-items:center; gap:7px; font-size:12px; font-weight:500; }}
  .ticker-nums {{ display:flex; gap:10px; font-size:12px; }}
  .dot {{ width:6px; height:6px; border-radius:50%; display:inline-block; }}
  .dot-pos {{ background:var(--pos); }} .dot-neg {{ background:var(--neg); }}
  .layout-2col, .ledger-grid {{ display:grid; grid-template-columns:1fr 1.25fr; gap:28px; align-items:start; }}
  @media (max-width:1060px) {{ .layout-2col, .ledger-grid {{ grid-template-columns:1fr; }} }}
  .band {{ margin-bottom:26px; }}
  .sector-grid {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); border-top:1px solid var(--line); border-bottom:1px solid var(--line); }}
  @media (max-width:960px) {{ .sector-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} }}
  .sector-cell {{ padding:10px 12px; border-right:1px solid var(--line); display:flex; flex-direction:column; gap:6px; background:rgba(255,255,255,.015); }}
  .sector-cell:last-child {{ border-right:none; }}
  .sector-top, .sector-bot {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .all-sectors {{ margin-top:8px; }}
  .all-sectors summary {{ cursor:pointer; padding:4px 0; user-select:none; }}
  .watch-wrap {{ margin-top:12px; }}
  .block-title {{ display:flex; justify-content:space-between; align-items:baseline; padding-bottom:8px; border-bottom:1px solid var(--line-hi); margin-bottom:8px; font-size:12px; font-weight:600; text-transform:uppercase; letter-spacing:.03em; }}
  table {{ width:100%; border-collapse:collapse; }}
  th {{ text-align:left; font-size:11px; font-weight:500; color:var(--dim); padding:6px 8px; border-bottom:1px solid var(--line); }}
  td {{ padding:8px; border-bottom:1px solid var(--line); vertical-align:middle; }}
  th.num, td.num {{ text-align:right; }}
  .clickable-row {{ cursor:pointer; transition:background .12s; }}
  .clickable-row:hover td, .signal-row.clickable-row:hover {{ background:rgba(255,255,255,.04); }}
  .br-line {{ display:inline-block; width:40px; height:2px; background:var(--line-hi); vertical-align:middle; margin-right:5px; }}
  .br-line span {{ display:block; height:100%; background:var(--pos); }}
  .signal-list {{ display:flex; flex-direction:column; border-top:1px solid var(--line); }}
  .signal-row {{ display:grid; grid-template-columns:1.6fr 1fr 1.2fr .9fr 1.5fr; gap:12px; align-items:center; padding:11px 12px; border-bottom:1px solid var(--line); border-left:2px solid var(--pos); background:rgba(34,197,94,.03); }}
  @media (max-width:860px) {{ .signal-row {{ grid-template-columns:1fr 1fr; }} }}
  .sig-metric {{ display:flex; flex-direction:column; gap:2px; font-size:12px; }}
  .sig-metric.right {{ text-align:right; }}
  .sig-metric .label {{ font-size:10px; color:var(--dim); }}
  .empty-note {{ padding:14px 0; color:var(--muted); font-size:12px; border-bottom:1px solid var(--line); }}
  .ledger-wrap {{ margin-top:26px; padding-top:18px; border-top:1px solid var(--line-hi); }}
  .inspector {{ position:fixed; top:0; right:0; width:min(560px,100vw); height:100vh; background:var(--bg); border-left:1px solid var(--line-hi); z-index:50; transform:translateX(100%); transition:transform .18s ease; display:flex; flex-direction:column; }}
  .inspector.open {{ transform:translateX(0); }}
  .insp-hdr {{ display:flex; justify-content:space-between; align-items:center; padding:14px 18px; border-bottom:1px solid var(--line); }}
  .insp-body {{ padding:16px 18px 32px; overflow-y:auto; display:flex; flex-direction:column; gap:18px; }}
  .insp-close {{ background:none; border:1px solid var(--line-hi); color:var(--muted); padding:4px 10px; font-size:12px; cursor:pointer; border-radius:4px; }}
  .copy-btn {{ background:none; border:1px solid var(--line-hi); color:var(--muted); padding:2px 8px; font-size:10px; cursor:pointer; border-radius:3px; }}
  .copy-btn:hover {{ color:var(--text); border-color:var(--muted); }}
  .tf-tabs {{ display:flex; gap:4px; }}
  .tf-btn {{ background:none; border:1px solid var(--line); color:var(--muted); padding:3px 10px; font-size:11px; cursor:pointer; border-radius:3px; }}
  .tf-btn.active {{ border-color:var(--text); color:var(--text); }}
  .chart-box {{ border-top:1px solid var(--line); border-bottom:1px solid var(--line); padding:8px 0; }}
  .k-hit {{ cursor:pointer; }} .k-hit:hover {{ fill:rgba(255,255,255,.06); }}
  .drill-box {{ margin-top:10px; padding-top:10px; border-top:1px solid var(--line-hi); }}
  .drill-hdr {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px; }}
  .chk-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:6px 14px; }}
  .chk-item {{ display:flex; justify-content:space-between; font-size:12px; padding:4px 0; border-bottom:1px solid var(--line); }}
  .inspector {{ height:100dvh; }}
  details.band > summary {{ cursor:pointer; list-style:none; user-select:none; }}
  details.band > summary::-webkit-details-marker {{ display:none; }}
  details.band > summary > span:first-child::before {{ content:'▸'; display:inline-block; width:14px; color:var(--dim); }}
  details.band[open] > summary > span:first-child::before {{ content:'▾'; }}
  .band-body {{ max-height:62vh; overflow:auto; overscroll-behavior:contain; -webkit-overflow-scrolling:touch; }}
  .band-body thead th {{ position:sticky; top:0; background:var(--bg); z-index:1; }}
  .ledger-wrap {{ margin-top:0; padding-top:0; border-top:none; }}
  @media (max-width:640px) {{
    body {{ font-size:14px; -webkit-text-size-adjust:100%; }}
    .wrap {{ padding:12px 12px calc(32px + env(safe-area-inset-bottom)); }}
    .hdr {{ gap:8px; margin-bottom:16px; }}
    .hdr-title .small {{ display:none; }}
    .hdr-actions {{ width:100%; justify-content:space-between; gap:8px; }}
    .nav a, .rescan, .insp-close, .tf-btn {{ padding:9px 14px; }}
    .ticker-strip {{ grid-template-columns:1fr; }}
    .ticker-item {{ border-right:none; border-bottom:1px solid var(--line); }}
    .ticker-item:last-child {{ border-bottom:none; }}
    .sector-grid {{ grid-template-columns:1fr; }}
    .sector-cell {{ border-right:none; border-bottom:1px solid var(--line); }}
    .sector-cell:last-child {{ border-bottom:none; }}
    .signal-row {{ grid-template-columns:1fr 1fr; }}
    .band-body {{ max-height:70dvh; }}
    .band-body table {{ white-space:nowrap; }}
    .block-title {{ flex-wrap:wrap; gap:4px; }}
    td, th {{ padding:10px 8px; }}
    .inspector {{ width:100vw; border-left:none; }}
    .insp-hdr {{ padding:12px 14px; padding-top:calc(12px + env(safe-area-inset-top)); }}
    .insp-body {{ padding:14px 14px calc(32px + env(safe-area-inset-bottom)); }}
    .chk-grid {{ grid-template-columns:1fr; }}
  }}
</style></head><body>
<div class="wrap">
  <header class="hdr">
    <div class="hdr-title">ETF Pullback Scanner <span class="mono dim small">· Stage 2 + Pullback / Spring</span></div>
    <div class="hdr-actions">
      <nav class="nav">
        <a class="{'active' if active_market=='CN' else ''}" href="/?m=CN">CN</a>
        <a class="{'active' if active_market=='US' else ''}" href="/?m=US">US</a>
      </nav>
      <a class="rescan mono" href="/?m={html.escape(active_market)}&refresh=1">RESCAN {html.escape(as_of)}</a>
    </div>
  </header>
  {sections_html}
</div>
<aside id="inspector" class="inspector" aria-hidden="true">
  <div class="insp-hdr">
    <div><span id="insp-title" class="strong">Stock Dossier</span> <span id="insp-sub" class="mono dim small"></span></div>
    <button id="insp-close" class="insp-close mono" type="button">ESC</button>
  </div>
  <div id="insp-body" class="insp-body"><div class="dim small mono">点击任意标的查看 K 线与买卖点...</div></div>
</aside>
<script>
(() => {{
  const insp = document.getElementById('inspector');
  const titleEl = document.getElementById('insp-title');
  const subEl = document.getElementById('insp-sub');
  const bodyEl = document.getElementById('insp-body');
  let curData = null, curTf = 'daily', drillDate = null, drillTf = 'm30', drillData = null, drillLoading = false;

  const closeInsp = () => {{ insp.classList.remove('open'); insp.setAttribute('aria-hidden', 'true'); }};
  document.getElementById('insp-close').onclick = closeInsp;
  document.addEventListener('keydown', e => {{ if (e.key === 'Escape') closeInsp(); }});
  // axis lock: each gesture scrolls a block horizontally OR vertically, never diagonally
  document.querySelectorAll('.band-body').forEach(el => {{
    let x0 = 0, y0 = 0, axis = null, lockX = 0, lockY = 0;
    el.addEventListener('touchstart', e => {{
      if (e.touches.length !== 1) return;
      axis = null; x0 = e.touches[0].clientX; y0 = e.touches[0].clientY;
      lockX = el.scrollLeft; lockY = el.scrollTop;
    }}, {{ passive: true }});
    el.addEventListener('touchmove', e => {{
      if (e.touches.length !== 1) return;
      const dx = e.touches[0].clientX - x0, dy = e.touches[0].clientY - y0;
      if (!axis) {{
        if (Math.abs(dx) + Math.abs(dy) < 6) return;
        axis = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y';
      }}
      e.preventDefault();
      if (axis === 'x') el.scrollLeft = lockX - dx;
      else el.scrollTop = lockY - dy;
    }}, {{ passive: false }});
    el.addEventListener('wheel', e => {{
      if (!e.deltaX || !e.deltaY) return;
      e.preventDefault();
      Math.abs(e.deltaX) > Math.abs(e.deltaY) ? el.scrollBy(e.deltaX, 0) : el.scrollBy(0, e.deltaY);
    }}, {{ passive: false }});
  }});
  // remember each block's collapsed state across reloads/rescans
  document.querySelectorAll('details.band[data-key]').forEach(d => {{
    const k = 'band:' + d.dataset.key;
    if (localStorage.getItem(k) === '0') d.open = false;
    d.addEventListener('toggle', () => localStorage.setItem(k, d.open ? '1' : '0'));
  }});

  function renderChart(bars, levels, markers, opts) {{
    if (!bars || !bars.length) return '<div class="empty-note">暂无 K 线数据</div>';
    const o = opts || {{}};
    const W = 520, H = o.height || 220, pad = {{ l: 6, r: 54, t: 14, b: 20 }};
    const prices = bars.flatMap(b => [b.high, b.low, b.ma20, o.hideMa60 ? null : b.ma60].filter(v => v != null));
    Object.values(levels || {{}}).filter(v => v != null).forEach(v => prices.push(v));
    const minP = Math.min(...prices) * 0.992, maxP = Math.max(...prices) * 1.008;
    const span = Math.max(maxP - minP, 1e-6);
    const y = p => pad.t + (1 - (p - minP) / span) * (H - pad.t - pad.b);
    const cw = (W - pad.l - pad.r) / bars.length;
    const x = i => pad.l + i * cw + cw / 2;

    let svg = `<svg viewBox="0 0 ${{W}} ${{H}}" width="100%" style="display:block">`;
    for (const [k, col, lbl] of [['support', '#8a919e', 'SUP'], ['stop', '#ef4444', 'STOP'], ['breakeven', '#22c55e', '1R']]) {{
      const val = levels && levels[k];
      if (val != null) {{
        const yy = y(val).toFixed(1);
        svg += `<line x1="${{pad.l}}" y1="${{yy}}" x2="${{W - pad.r}}" y2="${{yy}}" stroke="${{col}}" stroke-width="1" stroke-dasharray="3,3" opacity="0.75"/>`;
        svg += `<text x="${{W - pad.r + 4}}" y="${{Number(yy) + 3}}" fill="${{col}}" font-size="9" font-family="JetBrains Mono">${{lbl}} ${{val.toFixed(2)}}</text>`;
      }}
    }}
    const poly = (key, col) => {{
      const pts = bars.map((b, i) => b[key] != null ? `${{x(i).toFixed(1)}},${{y(b[key]).toFixed(1)}}` : null).filter(Boolean);
      return pts.length > 1 ? `<polyline fill="none" stroke="${{col}}" stroke-width="1.2" points="${{pts.join(' ')}}"/>` : '';
    }};
    svg += (o.hideMa60 ? '' : poly('ma60', '#575e6b')) + poly('ma20', '#eab308');

    bars.forEach((b, i) => {{
      const day = b.date.slice(0, 10);
      if (o.selectedDate && day === o.selectedDate) {{
        const xx = x(i).toFixed(1);
        svg += `<line x1="${{xx}}" y1="${{pad.t}}" x2="${{xx}}" y2="${{H - pad.b}}" stroke="#eceef2" stroke-width="1" stroke-dasharray="2,2" opacity="0.65"/>`;
      }}
      const col = b.close >= b.open ? '#22c55e' : '#ef4444';
      const xx = x(i).toFixed(1);
      const top = y(Math.max(b.open, b.close)), bot = y(Math.min(b.open, b.close));
      const bh = Math.max(bot - top, 1);
      const bw = Math.min(Math.max(cw * 0.64, 3), 24);
      svg += `<line x1="${{xx}}" y1="${{y(b.high).toFixed(1)}}" x2="${{xx}}" y2="${{y(b.low).toFixed(1)}}" stroke="${{col}}" stroke-width="1"/>`;
      svg += `<rect x="${{(x(i) - bw / 2).toFixed(1)}}" y="${{top.toFixed(1)}}" width="${{bw.toFixed(1)}}" height="${{bh.toFixed(1)}}" fill="${{col}}"/>`;
      if (o.timeAxis) {{
        const step = Math.max(1, Math.ceil(bars.length / 8));
        if (i % step === 0 || i === bars.length - 1) {{
          const tm = b.date.length >= 16 ? b.date.slice(11, 16) : b.date;
          svg += `<text x="${{xx}}" y="${{H - 4}}" text-anchor="middle" fill="#8a919e" font-size="9" font-family="JetBrains Mono">${{tm}}</text>`;
        }}
      }}
      if (o.clickable) {{
        svg += `<rect class="k-hit" data-date="${{day}}" x="${{(pad.l + i * cw).toFixed(1)}}" y="${{pad.t}}" width="${{cw.toFixed(2)}}" height="${{(H - pad.t - pad.b).toFixed(1)}}" fill="transparent"><title>${{day}} O:${{b.open.toFixed(2)}} H:${{b.high.toFixed(2)}} L:${{b.low.toFixed(2)}} C:${{b.close.toFixed(2)}}</title></rect>`;
      }}
    }});

    (markers || []).forEach(m => {{
      const idx = bars.findIndex(b => b.date.slice(0, 10) === m.date.slice(0, 10));
      if (idx >= 0) {{
        const xx = x(idx), isBuy = m.kind === 'buy', col = isBuy ? '#22c55e' : '#ef4444';
        const yy = isBuy ? y(bars[idx].low) + 10 : y(bars[idx].high) - 10;
        const pts = isBuy ? `${{xx}},${{yy - 7}} ${{xx - 5}},${{yy + 2}} ${{xx + 5}},${{yy + 2}}` : `${{xx}},${{yy + 7}} ${{xx - 5}},${{yy - 2}} ${{xx + 5}},${{yy - 2}}`;
        svg += `<polygon points="${{pts}}" fill="${{col}}"/>`;
      }}
    }});

    if (o.timeAxis) {{
      const lo = Math.min(...bars.map(b => b.low)), hi = Math.max(...bars.map(b => b.high));
      svg += `<text x="${{W - pad.r + 4}}" y="${{pad.t + 6}}" fill="#8a919e" font-size="9" font-family="JetBrains Mono">${{hi.toFixed(2)}}</text>`;
      svg += `<text x="${{W - pad.r + 4}}" y="${{H - pad.b}}" fill="#8a919e" font-size="9" font-family="JetBrains Mono">${{lo.toFixed(2)}}</text>`;
    }} else {{
      const last = bars[bars.length - 1];
      const hint = o.clickable ? ' · 点击日线透视 30M/60M' : '';
      svg += `<text x="${{pad.l}}" y="${{H - 4}}" fill="#575e6b" font-size="9" font-family="JetBrains Mono">${{bars[0].date}} → ${{last.date}} (MA20黄/MA60灰${{hint}})</text>`;
    }}
    return svg + '</svg>';
  }}

  async function openDrill(dateStr) {{
    if (!curData) return;
    drillDate = dateStr; drillLoading = true; drillData = null;
    paintInspector();
    try {{
      const r = await fetch(`/api/kline_drill?market=${{encodeURIComponent(curData.market)}}&code=${{encodeURIComponent(curData.code)}}&date=${{encodeURIComponent(dateStr)}}`);
      drillData = await r.json();
    }} catch {{
      drillData = {{ date: dateStr, m30: [], m60: [] }};
    }}
    drillLoading = false;
    paintInspector();
  }}

  function paintInspector() {{
    if (!curData) return;
    const bars = curTf === 'daily' ? curData.daily : curData.m30;
    const chk = (curData.checklist || []).map(c =>
      `<div class="chk-item"><span>${{c.ok ? '<span class="pos">✓</span>' : '<span class="dim">·</span>'}} ${{c.label}}</span><span class="mono dim">${{c.detail}}</span></div>`
    ).join('');
    const logs = (curData.decisions || []).length
      ? `<table><thead><tr><th>日期</th><th>动作</th><th class="num">价格</th><th class="num">股数</th></tr></thead><tbody>${{
          curData.decisions.map(r => `<tr><td class="mono dim small">${{r.date}}</td><td class="mono ${{r.action==='BUY'?'pos':(r.action.startsWith('SELL')?'neg':'muted')}}">${{r.action}}</td><td class="mono num">${{r.price.toFixed(2)}}</td><td class="mono num">${{r.shares}}</td></tr>`).join('')
        }}</tbody></table>`
      : '<div class="empty-note">暂无该标的自动成交流水。</div>';

    let drillHtml = '';
    if (curTf === 'daily' && drillDate) {{
      const dBar = (curData.daily || []).find(b => b.date.slice(0, 10) === drillDate);
      const pct = dBar && dBar.open ? ((dBar.close / dBar.open - 1) * 100) : 0;
      const pctCls = pct >= 0 ? 'pos' : 'neg';
      const summary = dBar ? `O ${{dBar.open.toFixed(2)}} H ${{dBar.high.toFixed(2)}} L ${{dBar.low.toFixed(2)}} C <span class="${{pctCls}}">${{dBar.close.toFixed(2)}} (${{pct >= 0 ? '+' : ''}}${{pct.toFixed(2)}}%)</span>` : '';
      const subBars = drillData ? (drillData[drillTf] || []) : [];
      const body = drillLoading
        ? '<div class="dim small mono" style="padding:10px 0">LOADING INTRADAY...</div>'
        : (subBars.length
            ? renderChart(subBars, null, null, {{ height: 165, timeAxis: true, hideMa60: true }})
            : '<div class="empty-note">该日期超出数据源分钟线回溯范围（A股30M约40日/60M约80日，美股约60日）。</div>');
      drillHtml = `<div class="drill-box">
        <div class="drill-hdr">
          <div class="mono small"><span class="strong">透视 ${{drillDate}}</span> <span class="dim">${{summary}}</span></div>
          <div class="tf-tabs">
            <button class="tf-btn mono ${{drillTf==='m30'?'active':''}}" data-dtf="m30">30M</button>
            <button class="tf-btn mono ${{drillTf==='m60'?'active':''}}" data-dtf="m60">60M</button>
            <button class="tf-btn mono" data-dtf="close">×</button>
          </div>
        </div>
        <div>${{body}}</div>
      </div>`;
    }}

    bodyEl.innerHTML = `
      <div>
        <div class="block-title">
          <span>K 线与买卖点标记</span>
          <div class="tf-tabs">
            <button class="tf-btn mono ${{curTf==='daily'?'active':''}}" data-tf="daily">1D 日线</button>
            <button class="tf-btn mono ${{curTf==='m30'?'active':''}}" data-tf="m30">30M 窗口</button>
          </div>
        </div>
        <div class="chart-box">${{renderChart(bars, curData.levels, curData.markers, {{ clickable: curTf === 'daily', selectedDate: drillDate }})}}${{drillHtml}}</div>
      </div>
      <div>
        <div class="block-title"><span>策略条件拆解</span><span class="mono dim small">${{curData.signal_type}}</span></div>
        <div class="chk-grid">${{chk || '<div class="dim small">无信号评估</div>'}}</div>
      </div>
      <div>
        <div class="block-title"><span>专属操作流水</span><span class="mono dim small">${{(curData.decisions||[]).length}} OPS</span></div>
        ${{logs}}
      </div>`;
    bodyEl.querySelectorAll('.tf-btn[data-tf]').forEach(btn => btn.onclick = () => {{ curTf = btn.dataset.tf; paintInspector(); }});
    bodyEl.querySelectorAll('.tf-btn[data-dtf]').forEach(btn => btn.onclick = () => {{
      if (btn.dataset.dtf === 'close') {{ drillDate = null; drillData = null; }}
      else {{ drillTf = btn.dataset.dtf; }}
      paintInspector();
    }});
    bodyEl.querySelectorAll('.k-hit').forEach(hit => hit.onclick = () => openDrill(hit.dataset.date));
  }}

  document.querySelectorAll('.copy-btn').forEach(btn => {{
    btn.addEventListener('click', async e => {{
      e.stopPropagation();
      try {{ await navigator.clipboard.writeText(btn.dataset.copy); btn.textContent = 'COPIED'; setTimeout(() => btn.textContent = 'COPY', 1200); }} catch {{}}
    }});
  }});
  document.querySelectorAll('.clickable-row').forEach(el => {{
    el.addEventListener('click', async () => {{
      const m = el.dataset.market, code = el.dataset.code;
      titleEl.textContent = code; subEl.textContent = m + ' · 加载中...';
      bodyEl.innerHTML = '<div class="dim small mono">LOADING...</div>';
      insp.classList.add('open'); insp.setAttribute('aria-hidden', 'false');
      const r = await fetch(`/api/stock?market=${{encodeURIComponent(m)}}&code=${{encodeURIComponent(code)}}`);
      curData = await r.json(); curTf = 'daily'; drillDate = null; drillData = null; drillLoading = false;
      titleEl.textContent = `${{curData.name}} (${{curData.code}})`;
      subEl.textContent = `${{curData.market}} · ${{curData.etf_name || ''}}`;
      paintInspector();
    }});
  }});
}})();
</script>
</body></html>"""


def serve_dashboard(report_dir: Path, state_dir: Path, port: int = 8000) -> None:
    """Zero-dependency HTTP dashboard for local or InstaBox (boxd) hosting."""
    lock = threading.Lock()
    cache: dict[str, MarketScanResult] = {}

    def _tick_orders(
        m: str,
        res: MarketScanResult,
        state: PortfolioState,
        check_climax: bool = False,
    ) -> tuple[PortfolioState, list[SmartOrder], list[DecisionRecord]]:
        orders = load_orders(state_dir / f"orders_{m.lower()}.json")
        watch_codes = [p.code for p in state.positions] + [o.code for o in orders if o.status == "ACTIVE"]
        if watch_codes:
            live = fetch_live_prices(m, watch_codes)
            climax_signals: dict[str, tuple[str, float, float, float, float]] = {}
            if check_climax and live:
                bpd_30, bpd_60 = (8, 4) if m == "CN" else (13, 7)
                for p in state.positions:
                    px = live.get(p.code, 0.0)
                    if px <= p.entry_price:
                        continue
                    daily_df = res.quotes.get(p.code)
                    for scale, bpd, lbl in ((30, bpd_30, "30M"), (60, bpd_60, "60M")):
                        idf = fetch_intraday_series(m, p.code, scale=scale)
                        hit = check_intraday_climax(daily_df, idf, bars_per_day=bpd)
                        if hit is not None:
                            climax_signals[p.code] = (lbl, hit[0], hit[1], hit[2], hit[3])
                            break
            if live:
                state, orders, _ = process_intraday_orders(m, state_dir, live, climax_signals=climax_signals)
        recent = load_recent_decisions(state_dir / f"decisions_{m.lower()}.jsonl", limit=15)
        (report_dir / f"journal_{m.lower()}.md").write_text(render_journal_markdown(state, recent), encoding="utf-8")
        return state, orders, recent

    def get_results(mkt: str, force: bool = False) -> tuple[list[MarketScanResult], dict[str, tuple[PortfolioState, list[DecisionRecord], list[SmartOrder]]]]:
        targets = ["CN", "US"] if mkt == "ALL" else [mkt]
        report_dir.mkdir(parents=True, exist_ok=True)
        out: list[MarketScanResult] = []
        ledgers: dict[str, tuple[PortfolioState, list[DecisionRecord], list[SmartOrder]]] = {}
        with lock:
            for m in targets:
                if force or m not in cache:
                    res = run_market_scan(m)
                    cache[m] = res
                    (report_dir / f"latest_{m.lower()}.md").write_text(render_markdown(res), encoding="utf-8")
                    state, _ = run_decision_cycle(res, state_dir=state_dir)
                    sync_smart_orders(res, state, state_dir=state_dir)
                else:
                    res = cache[m]
                    state, _ = run_decision_cycle(res, state_dir=state_dir)
                state, orders, recent = _tick_orders(m, res, state)
                out.append(res)
                ledgers[m] = (state, recent, orders)
        return out, ledgers

    def _intraday_daemon() -> None:
        while True:
            time.sleep(60)
            now_cst = datetime.now(timezone(timedelta(hours=8)))
            if now_cst.weekday() >= 5:
                continue
            hhmm = now_cst.hour * 100 + now_cst.minute
            # Run during CN (09:30-15:05) or US (21:30-05:05 CST) trading windows
            in_cn = 930 <= hhmm <= 1505
            in_us = hhmm >= 2130 or hhmm <= 505
            targets = (["CN"] if in_cn else []) + (["US"] if in_us else [])
            if not targets:
                continue
            with lock:
                for m in targets:
                    if m in cache:
                        res = cache[m]
                        state, _ = run_decision_cycle(res, state_dir=state_dir)
                        _tick_orders(m, res, state, check_climax=True)

    intraday_cache: dict[tuple[str, str, int], tuple[float, Any]] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/health":
                self._send(200, "text/plain; charset=utf-8", "ok")
                return
            if parsed.path == "/api/stock":
                mkt = qs.get("market", ["CN"])[0].upper()
                code = qs.get("code", [""])[0].strip()
                if mkt not in ("CN", "US") or not code:
                    self._send(400, "application/json; charset=utf-8", json.dumps({"error": "missing market or code"}))
                    return
                results, ledgers = get_results(mkt, force=False)
                state, recent, _ = ledgers[mkt]
                payload = build_stock_detail_payload(results[0], code, state=state, decisions=recent, fetch_30m=True)
                self._send(200, "application/json; charset=utf-8", json.dumps(payload, ensure_ascii=False))
                return
            if parsed.path == "/api/kline_drill":
                mkt = qs.get("market", ["CN"])[0].upper()
                code = qs.get("code", [""])[0].strip()
                date_str = qs.get("date", [""])[0].strip()
                if mkt not in ("CN", "US") or not code or len(date_str) < 10:
                    self._send(400, "application/json; charset=utf-8", json.dumps({"error": "missing market, code, or date"}))
                    return
                payload = build_kline_drill_payload(mkt, code, date_str, intraday_cache=intraday_cache)
                self._send(200, "application/json; charset=utf-8", json.dumps(payload, ensure_ascii=False))
                return
            force = qs.get("refresh", ["0"])[0] == "1"
            mkt = qs.get("m", ["CN"])[0].upper()
            if mkt not in ("CN", "US"):
                mkt = "CN"
            results, ledgers = get_results(mkt, force=force)
            self._send(200, "text/html; charset=utf-8", render_dashboard_html(results, active_market=mkt, ledgers=ledgers))

        def _send(self, code: int, ctype: str, body: str) -> None:
            raw = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, fmt: str, *args) -> None:
            return

    get_results("ALL", force=False)
    threading.Thread(target=_intraday_daemon, daemon=True).start()
    print(f"Serving ETF Pullback Dashboard on http://0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Top-Down ETF Momentum + Stock Pullback Scanner & Decision Ledger")
    parser.add_argument("--market", choices=["cn", "us", "all"], default="all", help="Market to scan")
    parser.add_argument("--capital", type=float, default=None, help="Total account capital")
    parser.add_argument("--top-n", type=int, default=4, help="Number of top Stage-2 ETFs to penetrate")
    parser.add_argument("--out-dir", type=Path, default=Path("reports"), help="Output directory for markdown reports")
    parser.add_argument("--state-dir", type=Path, default=Path("state"), help="Directory for portfolio ledger and decision logs")
    parser.add_argument("--no-decide", action="store_true", help="Skip autonomous portfolio decision step")
    parser.add_argument("--serve", type=int, default=None, metavar="PORT", help="Run live HTTP dashboard on PORT")
    args = parser.parse_args()

    if args.serve is not None:
        serve_dashboard(args.out_dir, args.state_dir, port=args.serve)
        return

    markets = ["CN", "US"] if args.market == "all" else [args.market.upper()]
    args.out_dir.mkdir(parents=True, exist_ok=True)

    for m in markets:
        res = run_market_scan(m, capital=args.capital, top_n=args.top_n)
        md = render_markdown(res)
        out_file = args.out_dir / f"latest_{m.lower()}.md"
        out_file.write_text(md, encoding="utf-8")
        print(md)
        print(f"\n[Saved] {out_file}\n")

        if not args.no_decide:
            state, new_recs = run_decision_cycle(res, state_dir=args.state_dir)
            sync_smart_orders(res, state, state_dir=args.state_dir)
            recent = load_recent_decisions(args.state_dir / f"decisions_{m.lower()}.jsonl", limit=20)
            journal_md = render_journal_markdown(state, recent)
            journal_file = args.out_dir / f"journal_{m.lower()}.md"
            journal_file.write_text(journal_md, encoding="utf-8")
            print(journal_md)
            print(f"\n[Decision Cycle] {len(new_recs)} new ops | [Saved] {journal_file}\n")


if __name__ == "__main__":
    main()
