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


def serve_dashboard(report_dir: Path, port: int = 8000) -> None:
    """Zero-dependency HTTP dashboard for local or InstaBox (boxd) hosting."""
    lock = threading.Lock()

    def ensure_reports(force: bool = False) -> tuple[str, str]:
        report_dir.mkdir(parents=True, exist_ok=True)
        cn_path = report_dir / "latest_cn.md"
        us_path = report_dir / "latest_us.md"
        with lock:
            if force or not cn_path.exists():
                cn_path.write_text(render_markdown(run_market_scan("CN")), encoding="utf-8")
            if force or not us_path.exists():
                us_path.write_text(render_markdown(run_market_scan("US")), encoding="utf-8")
            return cn_path.read_text(encoding="utf-8"), us_path.read_text(encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/health":
                self._send(200, "text/plain; charset=utf-8", "ok")
                return
            force = qs.get("refresh", ["0"])[0] == "1"
            mkt = qs.get("m", ["ALL"])[0].upper()
            cn_md, us_md = ensure_reports(force=force)
            content = cn_md if mkt == "CN" else (us_md if mkt == "US" else f"{cn_md}\n\n---\n\n{us_md}")
            page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ETF Pullback Strategy Scanner</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; max-width: 1080px; margin: 2rem auto; padding: 0 1rem; background: #0f172a; color: #e2e8f0; line-height: 1.6; }}
  .bar {{ display: flex; gap: .75rem; align-items: center; flex-wrap: wrap; margin-bottom: 1.5rem; padding-bottom: 1rem; border-bottom: 1px solid #334155; }}
  a.btn {{ text-decoration: none; padding: .45rem .9rem; border-radius: 6px; background: #1e293b; color: #f8fafc; border: 1px solid #475569; font-size: .9rem; }}
  a.btn.active, a.btn.refresh {{ background: #2563eb; border-color: #3b82f6; }}
  pre {{ white-space: pre-wrap; word-break: break-word; background: #1e293b; padding: 1.25rem; border-radius: 10px; border: 1px solid #334155; font-size: .9rem; overflow-x: auto; }}
</style></head><body>
<div class="bar">
  <strong>📈 ETF 顺势 + 个股回踩扫描看板</strong>
  <a class="btn {'active' if mkt=='ALL' else ''}" href="/?m=ALL">全部 (CN+US)</a>
  <a class="btn {'active' if mkt=='CN' else ''}" href="/?m=CN">A 股 (CN)</a>
  <a class="btn {'active' if mkt=='US' else ''}" href="/?m=US">美股 (US)</a>
  <a class="btn refresh" href="/?m={html.escape(mkt)}&refresh=1">🔄 立即重新扫描</a>
</div>
<pre>{html.escape(content)}</pre>
</body></html>"""
            self._send(200, "text/html; charset=utf-8", page)

        def _send(self, code: int, ctype: str, body: str) -> None:
            raw = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, fmt: str, *args) -> None:
            return

    ensure_reports(force=False)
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
