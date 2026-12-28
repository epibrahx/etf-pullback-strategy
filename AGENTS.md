# AGENTS.md — AI Agent Onboarding & Architecture Guide

> **Purpose**: This file gives any AI coding/trading agent immediate context on the design philosophy, non-obvious invariants, and operational workflow of `etf-pullback-strategy`.
> For the full chronological design discussion and rationale, read [`docs/CONVERSATION_ARCHIVE.md`](./docs/CONVERSATION_ARCHIVE.md) and [`docs/SOP.md`](./docs/SOP.md).

---

## 1. Core Strategy Philosophy (Do Not Violate)

1. **No Invented Indicators**: Every rule is assembled from battle-tested industry modules:
   - **Macro & Sector Selection**: Antonacci Dual Momentum + Stan Weinstein Stage 2 (`MA60` + `20D/60D` momentum).
   - **Breadth Guard**: At least **60%** of an ETF's core holdings must be bullish to prevent single mega-cap distortion.
   - **Stock Selection**: O'Neil Relative Strength (`RS`) — only buy sector leaders outperforming their ETF, never laggards.
   - **Entry Timing**: **Pullback / Wyckoff Spring** (right-side reversal candle near `MA20` or prior box low on shrinking volume), NOT high-risk breakout chasing.
   - **Multi-Timeframe Confirmation**: Daily defines the universe & support zone; **30-minute** candles (`scale=30` / `interval=30m`) confirm intraday strength above `30m MA20` (15m was intentionally rejected due to noise and A-share `T+1` traps).
   - **Risk & Sizing**: Turtle risk-parity sizing — risk **1%** of total equity per trade, hard stop `1.5%` below local low, reject trades with stop width `> 7%`, max `25%` per stock, max `40%` per sector.

2. **Autonomous Decision Ledger (`state/`)**:
   - `decision.py` executes exits/stop-adjustments **before** new entries (`SELL_STOP` → `SELL_ETF_EXIT` → `SELL_MA20` → `SELL_CLIMAX_HALF` → `MOVE_STOP_BE` → `BUY`).
   - **Idempotency invariant**: `run_decision_cycle` checks `portfolio.last_run_date == scan_res.as_of_date` so re-running scans or refreshing the web dashboard on the same trading day never double-trades.

3. **UI Aesthetic Invariant (Keep Minimalist Hairline Terminal Style)**:
   - The user explicitly approved the current minimalist hairline dark terminal aesthetic (`#0c0d10` background, `1px` `#20232b` rules, `JetBrains Mono` `tabular-nums`, single-row ticker strip, borderless tables, `2px` green left-accent signal rows).
   - **Do NOT** reintroduce rounded card stacks, colorful pill badges, decorative logo blocks, emojis, or generic AI dashboard templates.

---

## 2. Repository Map

- `src/etf_pullback/universe.py` — Fixed non-overlapping sector ETFs + core liquid holdings for `CN` (24 sectors) and `US` (16 sectors).
- `src/etf_pullback/data.py` — Resilient market data fetchers:
  - `CN` daily: Eastmoney (`akshare`) with automatic circuit-breaker fallback to Sina (`scale=240`) and Tencent (`fqkline`).
  - `CN` 30m: Sina (`scale=30`), fetched **only** for daily `buy_signals + watch_signals` (and on-demand in `/api/stock`) to avoid rate limits.
  - `CN`/`US` live snapshot: `fetch_live_prices` (~100ms batch quote via Tencent `qt.gtimg.cn` for CN) used on dashboard loads to sync real-time PnL.
  - `US` daily & 30m: `yfinance` batch download.
- `src/etf_pullback/strategy.py` — Pure strategy math: `evaluate_etf`, `evaluate_stock_in_sector`, `evaluate_30m_trigger`, `calculate_position`.
- `src/etf_pullback/martin_luk.py` — Martin Luk playbook scanner (leader-based market health, EMA pullback/rally-short, parabolic & fake-out shorts, 0.3% risk sizing). Scanner-only: NOT wired into the decision ledger; see `docs/MARTIN_LUK.md`.
- `src/etf_pullback/decision.py` — Portfolio state machine (`portfolio_<mkt>.json`), append-only audit log (`decisions_<mkt>.jsonl`), `sync_positions_live_prices`, and markdown journal renderer.
- `src/etf_pullback/cli.py` — CLI entrypoint (`etf-scan`), 3-band funnel terminal dashboard (`--serve 8000`), `/api/stock` JSON endpoint, and slide-over SVG K-line/marker Inspector.
- `.github/workflows/` — `daily_scan.yml` (market close scan & ledger commit) and `wake_instabox.yml` (pre-close cron wake & refresh).
- `tests/test_strategy.py` — Pytest suite (7 unit tests covering sizing, breadth, pullback, spring, HTML rendering, decision lifecycle, and 30m trigger).
- `design/dashboard.pen` — `pen.dev` design artifact.
- `docs/` — [`SOP.md`](./docs/SOP.md) and [`CONVERSATION_ARCHIVE.md`](./docs/CONVERSATION_ARCHIVE.md).

---

## 3. Environment & Verification Rules

- **Verify in Cloud / InstaBox, not locally** (user preference): The reference runtime is InstaBox sandbox `etf-pullback` (or GitHub Actions).
- Run tests: `uv run pytest -v`
- Run full scan + decision cycle: `uv run etf-scan --market all --out-dir reports --state-dir state`
- Start web dashboard: `uv run etf-scan --serve 8000`
- **GitHub Actions note**: `.github/workflows/daily_scan.yml` runs on CN/US market close. Updating workflow files via PAT requires `workflow` scope.
