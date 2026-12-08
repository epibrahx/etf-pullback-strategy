import argparse
from dataclasses import dataclass, field, replace
from datetime import datetime
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse

from etf_pullback.data import fetch_cn_30m_batch, fetch_cn_batch, fetch_us_30m_batch, fetch_us_batch
from etf_pullback.decision import (
    DecisionRecord,
    PortfolioState,
    load_recent_decisions,
    render_journal_markdown,
    run_decision_cycle,
)
from etf_pullback.strategy import (
    SectorEval,
    StockSignal,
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
        f"> 测算总资金：`{cur}{res.capital:,.0f}` | 单笔最大本金风险：`1% ({cur}{res.capital * 0.01:,.0f})` | 单票仓位上限：`25%`",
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


def _render_ledger_block(state: PortfolioState | None, recent: list[DecisionRecord]) -> str:
    if state is None:
        return ""
    cur = state.currency
    unrealized = sum(p.unrealized_pnl for p in state.positions)
    eq_cls = "pos" if state.total_equity >= state.initial_capital else "neg"
    un_cls = "pos" if unrealized >= 0 else "neg"
    re_cls = "pos" if state.realized_pnl >= 0 else "neg"

    if not state.positions:
        pos_html = '<div class="empty-note">当前无自动持仓。</div>'
    else:
        prows = []
        for p in state.positions:
            p_cls = "pos" if p.unrealized_pnl >= 0 else "neg"
            be_txt = "已保本" if p.breakeven_moved else f"{p.breakeven_price:.2f}"
            prows.append(
                f"""<tr>
                  <td><span class="strong">{html.escape(p.name)}</span> <span class="mono dim">{html.escape(p.code)}</span> <span class="dim small">· {html.escape(p.etf_name)}</span></td>
                  <td class="mono num">{p.entry_price:.2f}</td>
                  <td class="mono num">{p.last_price:.2f}</td>
                  <td class="mono num">{p.shares:,}</td>
                  <td class="mono num neg">{p.current_stop:.2f}</td>
                  <td class="mono num muted">{be_txt}</td>
                  <td class="mono num {p_cls}">{cur}{p.unrealized_pnl:+,.0f}</td>
                </tr>"""
            )
        pos_html = f"""<table>
          <thead><tr><th>持仓标的</th><th class="num">成本</th><th class="num">现价</th><th class="num">股数</th><th class="num">当前止损</th><th class="num">1R触发</th><th class="num">浮盈</th></tr></thead>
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
                f"""<tr>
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

    return f"""<div class="ledger-wrap">
      <div class="block-title">
        <span>自动决策账本与操作流水</span>
        <span class="mono small">EQUITY <span class="{eq_cls}">{cur}{state.total_equity:,.0f}</span> · CASH {cur}{state.cash:,.0f} · REALIZED <span class="{re_cls}">{cur}{state.realized_pnl:+,.0f}</span> · UNREALIZED <span class="{un_cls}">{cur}{unrealized:+,.0f}</span></span>
      </div>
      <div class="layout-2col">
        <div>{pos_html}</div>
        <div>{log_html}</div>
      </div>
    </div>"""


def _render_market_section(
    res: MarketScanResult,
    state: PortfolioState | None = None,
    recent_decisions: list[DecisionRecord] | None = None,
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
    sector_rows = []
    for idx, s in enumerate(res.all_sectors[:10], start=1):
        is_top = s.code in top_codes
        row_cls = "row-top" if is_top else ""
        r20_cls = "pos" if s.ret_20d >= 0 else "neg"
        r60_cls = "pos" if s.ret_60d >= 0 else "neg"
        br_pct = min(max(int(round(s.breadth_ratio * 100)), 0), 100)
        status_txt = '<span class="pos">ACTIVE</span>' if is_top else ('<span class="muted">CAND</span>' if s.qualified else '<span class="dim">SKIP</span>')
        sector_rows.append(
            f"""<tr class="{row_cls}">
              <td class="mono dim">{idx:02d}</td>
              <td><span class="strong">{html.escape(s.name)}</span> <span class="mono dim">{html.escape(s.code)}</span></td>
              <td class="mono num {r20_cls}">{s.ret_20d:+.1%}</td>
              <td class="mono num {r60_cls}">{s.ret_60d:+.1%}</td>
              <td class="mono num"><span class="br-line"><span style="width:{br_pct}%"></span></span> {br_pct}%</td>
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
            rows.append(
                f"""<div class="signal-row">
                  <div class="sig-id">
                    <div class="strong">{html.escape(sig.name)} <span class="mono dim">{html.escape(sig.code)}</span></div>
                    <div class="dim small">{html.escape(sig.etf_name)} · {stype} · RS {sig.rs_vs_etf_20d:+.1%}</div>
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
                f"""<tr>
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
        <span class="mono dim small">CAPITAL {cur}{res.capital:,.0f} · RISK 1% ({cur}{res.capital * 0.01:,.0f}) · MAX 25%</span>
      </div>
      <div class="ticker-strip">{"".join(bench_items)}</div>
      <div class="layout-2col">
        <div class="col-left">
          <div class="block-title"><span>行业 ETF 动量榜</span><span class="mono dim small">STAGE 2 · BREADTH ≥60%</span></div>
          <table>
            <thead><tr><th>#</th><th>行业 ETF</th><th class="num">20D</th><th class="num">60D</th><th class="num">宽度</th><th class="num">状态</th></tr></thead>
            <tbody>{"".join(sector_rows)}</tbody>
          </table>
        </div>
        <div class="col-right">
          <div class="block">
            <div class="block-title"><span>右侧低吸买点（尾盘 14:45 确认）</span><span class="mono dim small">{len(res.buy_signals)} SIGNALS</span></div>
            {buy_html}
          </div>
          <div class="block">
            <div class="block-title"><span>支撑位观察池（等右侧止跌阳线）</span><span class="mono dim small">{len(res.watch_signals)} WATCHING</span></div>
            {watch_html}
          </div>
        </div>
      </div>
      {_render_ledger_block(state, recent_decisions or [])}
    </section>"""


def render_dashboard_html(
    results: list[MarketScanResult],
    active_market: str = "ALL",
    ledgers: dict[str, tuple[PortfolioState, list[DecisionRecord]]] | None = None,
) -> str:
    ledger_map = ledgers or {}
    sections_html = "".join(
        _render_market_section(
            r,
            state=ledger_map.get(r.market, (None, []))[0],
            recent_decisions=ledger_map.get(r.market, (None, []))[1],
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
  .layout-2col {{ display:grid; grid-template-columns:440px 1fr; gap:28px; align-items:start; }}
  @media (max-width:1060px) {{ .layout-2col {{ grid-template-columns:1fr; }} }}
  .col-right {{ display:flex; flex-direction:column; gap:26px; min-width:0; }}
  .block-title {{ display:flex; justify-content:space-between; align-items:baseline; padding-bottom:8px; border-bottom:1px solid var(--line-hi); margin-bottom:8px; font-size:12px; font-weight:600; text-transform:uppercase; letter-spacing:.03em; }}
  table {{ width:100%; border-collapse:collapse; }}
  th {{ text-align:left; font-size:11px; font-weight:500; color:var(--dim); padding:6px 8px; border-bottom:1px solid var(--line); }}
  td {{ padding:8px; border-bottom:1px solid var(--line); vertical-align:middle; }}
  th.num, td.num {{ text-align:right; }}
  tr.row-top td {{ background:rgba(255,255,255,.02); }}
  .br-line {{ display:inline-block; width:44px; height:2px; background:var(--line-hi); vertical-align:middle; margin-right:4px; }}
  .br-line span {{ display:block; height:100%; background:var(--pos); }}
  .signal-list {{ display:flex; flex-direction:column; border-top:1px solid var(--line); }}
  .signal-row {{ display:grid; grid-template-columns:1.6fr 1fr 1.2fr .9fr 1.5fr; gap:12px; align-items:center; padding:11px 12px; border-bottom:1px solid var(--line); border-left:2px solid var(--pos); background:rgba(34,197,94,.03); }}
  @media (max-width:860px) {{ .signal-row {{ grid-template-columns:1fr 1fr; }} }}
  .sig-metric {{ display:flex; flex-direction:column; gap:2px; font-size:12px; }}
  .sig-metric.right {{ text-align:right; }}
  .sig-metric .label {{ font-size:10px; color:var(--dim); }}
  .empty-note {{ padding:14px 0; color:var(--muted); font-size:12px; border-bottom:1px solid var(--line); }}
  .ledger-wrap {{ margin-top:26px; padding-top:18px; border-top:1px solid var(--line-hi); }}
</style></head><body>
<div class="wrap">
  <header class="hdr">
    <div class="hdr-title">ETF Pullback Scanner <span class="mono dim small">· Stage 2 + Pullback / Spring</span></div>
    <div class="hdr-actions">
      <nav class="nav">
        <a class="{'active' if active_market=='ALL' else ''}" href="/?m=ALL">ALL</a>
        <a class="{'active' if active_market=='CN' else ''}" href="/?m=CN">CN</a>
        <a class="{'active' if active_market=='US' else ''}" href="/?m=US">US</a>
      </nav>
      <a class="rescan mono" href="/?m={html.escape(active_market)}&refresh=1">RESCAN {html.escape(as_of)}</a>
    </div>
  </header>
  {sections_html}
</div>
</body></html>"""


def serve_dashboard(report_dir: Path, state_dir: Path, port: int = 8000) -> None:
    """Zero-dependency HTTP dashboard for local or InstaBox (boxd) hosting."""
    lock = threading.Lock()
    cache: dict[str, MarketScanResult] = {}

    def get_results(mkt: str, force: bool = False) -> tuple[list[MarketScanResult], dict[str, tuple[PortfolioState, list[DecisionRecord]]]]:
        targets = ["CN", "US"] if mkt == "ALL" else [mkt]
        report_dir.mkdir(parents=True, exist_ok=True)
        out: list[MarketScanResult] = []
        ledgers: dict[str, tuple[PortfolioState, list[DecisionRecord]]] = {}
        with lock:
            for m in targets:
                if force or m not in cache:
                    res = run_market_scan(m)
                    cache[m] = res
                    (report_dir / f"latest_{m.lower()}.md").write_text(render_markdown(res), encoding="utf-8")
                    state, _ = run_decision_cycle(res, state_dir=state_dir)
                    recent = load_recent_decisions(state_dir / f"decisions_{m.lower()}.jsonl", limit=15)
                    (report_dir / f"journal_{m.lower()}.md").write_text(render_journal_markdown(state, recent), encoding="utf-8")
                else:
                    res = cache[m]
                    state, _ = run_decision_cycle(res, state_dir=state_dir)
                    recent = load_recent_decisions(state_dir / f"decisions_{m.lower()}.jsonl", limit=15)
                out.append(res)
                ledgers[m] = (state, recent)
        return out, ledgers

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/health":
                self._send(200, "text/plain; charset=utf-8", "ok")
                return
            force = qs.get("refresh", ["0"])[0] == "1"
            mkt = qs.get("m", ["ALL"])[0].upper()
            if mkt not in ("ALL", "CN", "US"):
                mkt = "ALL"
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
            recent = load_recent_decisions(args.state_dir / f"decisions_{m.lower()}.jsonl", limit=20)
            journal_md = render_journal_markdown(state, recent)
            journal_file = args.out_dir / f"journal_{m.lower()}.md"
            journal_file.write_text(journal_md, encoding="utf-8")
            print(journal_md)
            print(f"\n[Decision Cycle] {len(new_recs)} new ops | [Saved] {journal_file}\n")


if __name__ == "__main__":
    main()
