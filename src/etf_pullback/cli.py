import argparse
from dataclasses import dataclass
from datetime import datetime
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from urllib.parse import parse_qs, urlparse

from etf_pullback.data import fetch_cn_batch, fetch_us_batch
from etf_pullback.strategy import (
    SectorEval,
    StockSignal,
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
            "| 代码 | 名称 | 所属主线 | 现价 | 关键支撑位 | 20日超额RS | 量能萎缩比 | 预估止损宽 | 备注 |",
            "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
        ])
        for sig in res.watch_signals:
            p = sig.position
            lines.append(
                f"| `{sig.code}` | {sig.name} | {sig.etf_name} | {sig.close:.2f} | "
                f"{sig.support_level:.2f} | {sig.rs_vs_etf_20d:+.1%} | {sig.vol_shrink_ratio:.0%} | "
                f"{p.stop_pct:.1%} | 等待尾盘止跌阳线 ({p.note}) |"
            )

    lines.append("")
    return "\n".join(lines)


def _render_market_section(res: MarketScanResult) -> str:
    mkt_label = "A 股 (CN)" if res.market == "CN" else "美股 (US)"
    cur = res.currency

    bench_cards = []
    for code, name, close, ma60, ok in res.benchmarks:
        diff_pct = (close / ma60 - 1.0) if ma60 else 0.0
        badge_cls = "pill-green" if ok else "pill-red"
        badge_txt = "> MA60 多头" if ok else "< MA60 弱势"
        bench_cards.append(
            f"""<div class="kpi-card">
              <div class="kpi-top">
                <span class="kpi-name">{html.escape(name)} <span class="mono dim">{html.escape(code)}</span></span>
                <span class="pill {badge_cls}">{badge_txt}</span>
              </div>
              <div class="kpi-bot">
                <span class="kpi-val mono">{close:.3f}</span>
                <span class="kpi-sub mono">MA60 {ma60:.3f} ({diff_pct:+.1%})</span>
              </div>
            </div>"""
        )

    if not res.regime_bullish:
        return f"""<section class="market-block">
          <div class="section-head">
            <h2>{mkt_label} <span class="mono dim">({res.as_of_date})</span></h2>
            <span class="pill pill-red">熔断保护：全市场弱势，建议空仓/短债休息</span>
          </div>
          <div class="kpi-grid">{"".join(bench_cards)}</div>
        </section>"""

    top_codes = {s.code for s in res.top_sectors}
    sector_rows = []
    for idx, s in enumerate(res.all_sectors[:10], start=1):
        is_top = s.code in top_codes
        row_cls = "sec-row active" if is_top else "sec-row"
        tag_cls = "pill-green" if is_top else ("pill-blue" if s.qualified else "pill-muted")
        tag_txt = "主战场" if is_top else ("候选" if s.qualified else "过滤")
        r20_cls = "pos" if s.ret_20d >= 0 else "neg"
        br_pct = min(max(int(round(s.breadth_ratio * 100)), 0), 100)
        sector_rows.append(
            f"""<div class="{row_cls}">
              <div class="sec-left">
                <span class="rank mono">{idx:02d}</span>
                <div>
                  <div class="sec-name">{html.escape(s.name)} <span class="mono dim">{html.escape(s.code)}</span></div>
                  <div class="breadth-wrap">
                    <div class="breadth-bar"><div class="breadth-fill" style="width:{br_pct}%"></div></div>
                    <span class="mono dim">宽度 {br_pct}%</span>
                  </div>
                </div>
              </div>
              <div class="sec-right">
                <div class="sec-rets mono">
                  <span class="{r20_cls}">20D {s.ret_20d:+.1%}</span>
                  <span class="dim">60D {s.ret_60d:+.1%}</span>
                </div>
                <span class="pill {tag_cls}">{tag_txt}</span>
              </div>
            </div>"""
        )

    if not res.buy_signals:
        buy_html = '<div class="empty-box">今日主战场龙头暂无触发「缩量回踩止跌阳线」或「威科夫弹簧收回」的右侧买点（拒绝追高，继续等待回落）。</div>'
    else:
        cards = []
        for sig in res.buy_signals:
            p = sig.position
            stype = "回踩次低点" if sig.signal_type == "PULLBACK_BUY" else "威科夫弹簧"
            cards.append(
                f"""<div class="buy-card">
                  <div class="buy-head">
                    <div>
                      <div class="buy-title">{html.escape(sig.name)} <span class="mono dim">{html.escape(sig.code)}</span></div>
                      <div class="buy-sub">{html.escape(sig.etf_name)} · RS {sig.rs_vs_etf_20d:+.1%}</div>
                    </div>
                    <span class="pill pill-green">{stype}</span>
                  </div>
                  <div class="buy-mid">
                    <span class="buy-price mono">{cur}{sig.close:.2f}</span>
                    <span class="buy-pos mono">{p.shares:,} 股 · {cur}{p.amount:,.0f} ({p.weight_pct:.0%})</span>
                  </div>
                  <div class="buy-risk mono">
                    <span class="neg">硬止损 {p.stop_price:.2f} (-{p.stop_pct:.1%})</span>
                    <span class="amber">1R保本 {p.breakeven_price:.2f}</span>
                  </div>
                </div>"""
            )
        buy_html = f'<div class="buy-grid">{"".join(cards)}</div>'

    if not res.watch_signals:
        watch_html = '<div class="empty-box">暂无贴近 MA20 或前低 3.5% 以内的缩量领涨股。</div>'
    else:
        wrows = []
        for sig in res.watch_signals:
            p = sig.position
            rs_cls = "pos" if sig.rs_vs_etf_20d >= 0 else "neg"
            stp_cls = "" if p.valid else "neg"
            wrows.append(
                f"""<tr>
                  <td><div class="td-main">{html.escape(sig.name)} <span class="mono dim">{html.escape(sig.code)}</span></div><div class="td-sub">{html.escape(sig.etf_name)}</div></td>
                  <td class="mono num">{sig.close:.2f}</td>
                  <td class="mono num amber">{sig.support_level:.2f}</td>
                  <td class="mono num {rs_cls}">{sig.rs_vs_etf_20d:+.1%}</td>
                  <td class="mono num muted">{sig.vol_shrink_ratio:.0%}</td>
                  <td class="mono num {stp_cls}">{p.stop_pct:.1%}</td>
                  <td class="note {stp_cls}">{html.escape(p.note)}</td>
                </tr>"""
            )
        watch_html = f"""<div class="table-wrap"><table>
          <thead><tr><th>标的 / 主线</th><th class="num">现价</th><th class="num">关键支撑</th><th class="num">20日RS</th><th class="num">缩量比</th><th class="num">预估止损</th><th>风控状态</th></tr></thead>
          <tbody>{"".join(wrows)}</tbody>
        </table></div>"""

    return f"""<section class="market-block">
      <div class="section-head">
        <h2>{mkt_label} <span class="mono dim">({res.as_of_date})</span></h2>
        <span class="pill pill-muted">本金 {cur}{res.capital:,.0f} · 单笔风险 1% ({cur}{res.capital * 0.01:,.0f}) · 上限 25%</span>
      </div>
      <div class="kpi-grid">{"".join(bench_cards)}</div>
      <div class="split-grid">
        <div class="panel">
          <div class="panel-head"><h3>主战场行业 ETF 动量榜</h3><span class="pill pill-blue">Stage 2 · 宽度 ≥60%</span></div>
          <div class="sec-list">{"".join(sector_rows)}</div>
        </div>
        <div class="right-col">
          <div class="panel">
            <div class="panel-head"><h3>今日右侧确认低吸买点（尾盘 14:45 触发）</h3><span class="pill pill-green">{len(res.buy_signals)} 个可执行</span></div>
            {buy_html}
          </div>
          <div class="panel">
            <div class="panel-head"><h3>接近支撑观察池（设到价提醒，等右侧阳线）</h3><span class="pill pill-amber">{len(res.watch_signals)} 只观察中</span></div>
            {watch_html}
          </div>
        </div>
      </div>
    </section>"""


def render_dashboard_html(results: list[MarketScanResult], active_market: str = "ALL") -> str:
    sections_html = "".join(_render_market_section(r) for r in results)
    as_of = results[0].as_of_date if results else datetime.now().strftime("%Y-%m-%d")
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ETF Pullback // Top-Down Quant</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  :root {{ --bg:#090d16; --surface:#111827; --surface-alt:#161f30; --border:#1f2937; --border-hi:#2e3b4e; --text:#f9fafb; --muted:#9ca3af; --dim:#6b7280; --green:#10b981; --red:#ef4444; --amber:#f59e0b; --blue:#3b82f6; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:'Inter',-apple-system,BlinkMacSystemFont,sans-serif; font-size:13px; line-height:1.5; }}
  .mono {{ font-family:'JetBrains Mono',ui-monospace,monospace; font-variant-numeric:tabular-nums; }}
  .dim {{ color:var(--dim); }} .muted {{ color:var(--muted); }} .pos {{ color:var(--green); }} .neg {{ color:var(--red); }} .amber {{ color:var(--amber); }}
  .shell {{ max-width:1440px; margin:0 auto; padding:20px 24px 48px; display:flex; flex-direction:column; gap:24px; }}
  .topbar {{ display:flex; flex-wrap:wrap; gap:14px; justify-content:space-between; align-items:center; padding:14px 20px; background:var(--surface); border:1px solid var(--border); border-radius:12px; }}
  .brand {{ display:flex; align-items:center; gap:12px; }}
  .logo {{ width:30px; height:30px; border-radius:8px; background:var(--blue); display:grid; place-items:center; font-weight:700; font-size:12px; }}
  .brand-title {{ font-size:15px; font-weight:700; letter-spacing:.02em; }}
  .brand-sub {{ font-size:11px; color:var(--dim); }}
  .tabs {{ display:flex; gap:4px; padding:4px; background:var(--bg); border:1px solid var(--border); border-radius:8px; }}
  .tab {{ text-decoration:none; color:var(--muted); padding:6px 14px; border-radius:6px; font-size:12px; font-weight:500; }}
  .tab.active {{ background:var(--blue); color:var(--text); font-weight:600; }}
  .btn-scan {{ text-decoration:none; background:var(--blue); color:#fff; padding:8px 16px; border-radius:8px; font-size:12px; font-weight:600; }}
  .market-block {{ display:flex; flex-direction:column; gap:16px; }}
  .section-head {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:10px; }}
  .section-head h2 {{ margin:0; font-size:17px; font-weight:700; }}
  .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px; }}
  .kpi-card {{ background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:14px 16px; display:flex; flex-direction:column; gap:8px; }}
  .kpi-top, .kpi-bot {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .kpi-name {{ font-size:12px; color:var(--muted); font-weight:600; }}
  .kpi-val {{ font-size:20px; font-weight:700; }}
  .kpi-sub {{ font-size:11px; color:var(--dim); }}
  .split-grid {{ display:grid; grid-template-columns:430px 1fr; gap:20px; align-items:start; }}
  @media (max-width:1024px) {{ .split-grid {{ grid-template-columns:1fr; }} }}
  .right-col {{ display:flex; flex-direction:column; gap:20px; min-width:0; }}
  .panel {{ background:var(--surface); border:1px solid var(--border); border-radius:12px; padding:18px; display:flex; flex-direction:column; gap:14px; min-width:0; }}
  .panel-head {{ display:flex; justify-content:space-between; align-items:center; gap:10px; }}
  .panel-head h3 {{ margin:0; font-size:15px; font-weight:700; }}
  .pill {{ display:inline-flex; align-items:center; padding:3px 9px; border-radius:6px; font-size:11px; font-weight:600; white-space:nowrap; }}
  .pill-green {{ background:rgba(16,185,129,.12); color:var(--green); }}
  .pill-red {{ background:rgba(239,68,68,.12); color:var(--red); }}
  .pill-amber {{ background:rgba(245,158,11,.12); color:var(--amber); }}
  .pill-blue {{ background:rgba(59,130,246,.15); color:#60a5fa; }}
  .pill-muted {{ background:var(--surface-alt); color:var(--muted); }}
  .sec-list {{ display:flex; flex-direction:column; gap:8px; }}
  .sec-row {{ display:flex; justify-content:space-between; align-items:center; padding:10px 12px; border-radius:8px; background:var(--bg); border:1px solid var(--border); }}
  .sec-row.active {{ background:var(--surface-alt); border-color:var(--border-hi); }}
  .sec-left {{ display:flex; align-items:center; gap:10px; }}
  .rank {{ font-weight:700; color:var(--dim); width:20px; }}
  .sec-row.active .rank {{ color:var(--blue); }}
  .sec-name {{ font-weight:600; font-size:13px; }}
  .breadth-wrap {{ display:flex; align-items:center; gap:8px; margin-top:3px; font-size:11px; }}
  .breadth-bar {{ width:72px; height:5px; border-radius:99px; background:#1f2937; overflow:hidden; }}
  .breadth-fill {{ height:100%; background:var(--green); border-radius:99px; }}
  .sec-right {{ display:flex; align-items:center; gap:10px; }}
  .sec-rets {{ display:flex; flex-direction:column; align-items:flex-end; font-size:11px; }}
  .buy-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(250px,1fr)); gap:12px; }}
  .buy-card {{ background:var(--surface-alt); border:1px solid rgba(16,185,129,.45); border-radius:10px; padding:15px; display:flex; flex-direction:column; gap:10px; }}
  .buy-head, .buy-mid {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .buy-title {{ font-size:14px; font-weight:700; }}
  .buy-sub {{ font-size:11px; color:var(--muted); }}
  .buy-price {{ font-size:21px; font-weight:700; }}
  .buy-pos {{ font-size:12px; color:var(--green); font-weight:600; }}
  .buy-risk {{ display:flex; justify-content:space-between; padding:7px 10px; border-radius:6px; background:var(--bg); font-size:11px; font-weight:600; }}
  .table-wrap {{ overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; }}
  th {{ text-align:left; font-size:11px; color:var(--dim); font-weight:600; padding:8px 10px; background:var(--bg); border-bottom:1px solid var(--border); }}
  td {{ padding:10px; border-bottom:1px solid var(--border); vertical-align:middle; }}
  th.num, td.num {{ text-align:right; }}
  .td-main {{ font-weight:600; }} .td-sub {{ font-size:11px; color:var(--dim); }} .note {{ font-size:12px; color:var(--muted); }}
  .empty-box {{ padding:16px; border-radius:8px; background:var(--bg); border:1px dashed var(--border); color:var(--muted); }}
</style></head><body>
<div class="shell">
  <header class="topbar">
    <div class="brand">
      <div class="logo mono">EP</div>
      <div>
        <div class="brand-title">ETF PULLBACK // TOP-DOWN QUANT</div>
        <div class="brand-sub">Weinstein Stage 2 + Dual Momentum + O'Neil RS + Wyckoff Pullback</div>
      </div>
    </div>
    <nav class="tabs">
      <a class="tab {'active' if active_market=='ALL' else ''}" href="/?m=ALL">全部 (CN+US)</a>
      <a class="tab {'active' if active_market=='CN' else ''}" href="/?m=CN">A 股 (CN)</a>
      <a class="tab {'active' if active_market=='US' else ''}" href="/?m=US">美股 (US)</a>
    </nav>
    <a class="btn-scan" href="/?m={html.escape(active_market)}&refresh=1">↻ 立即重新扫描 ({html.escape(as_of)})</a>
  </header>
  {sections_html}
</div>
</body></html>"""


def serve_dashboard(report_dir: Path, port: int = 8000) -> None:
    """Zero-dependency HTTP dashboard for local or InstaBox (boxd) hosting."""
    lock = threading.Lock()
    cache: dict[str, MarketScanResult] = {}

    def get_results(mkt: str, force: bool = False) -> list[MarketScanResult]:
        targets = ["CN", "US"] if mkt == "ALL" else [mkt]
        report_dir.mkdir(parents=True, exist_ok=True)
        out: list[MarketScanResult] = []
        with lock:
            for m in targets:
                if force or m not in cache:
                    res = run_market_scan(m)
                    cache[m] = res
                    (report_dir / f"latest_{m.lower()}.md").write_text(render_markdown(res), encoding="utf-8")
                out.append(cache[m])
        return out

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
            results = get_results(mkt, force=force)
            self._send(200, "text/html; charset=utf-8", render_dashboard_html(results, active_market=mkt))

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
    parser = argparse.ArgumentParser(description="Top-Down ETF Momentum + Stock Pullback Scanner")
    parser.add_argument("--market", choices=["cn", "us", "all"], default="all", help="Market to scan")
    parser.add_argument("--capital", type=float, default=None, help="Total account capital")
    parser.add_argument("--top-n", type=int, default=4, help="Number of top Stage-2 ETFs to penetrate")
    parser.add_argument("--out-dir", type=Path, default=Path("reports"), help="Output directory for markdown reports")
    parser.add_argument("--serve", type=int, default=None, metavar="PORT", help="Run live HTTP dashboard on PORT")
    args = parser.parse_args()

    if args.serve is not None:
        serve_dashboard(args.out_dir, port=args.serve)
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


if __name__ == "__main__":
    main()
