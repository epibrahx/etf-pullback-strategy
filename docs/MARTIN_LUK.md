# Martin Luk Playbook — Implementation Notes

Branch `feat/martin-luk-playbook` translates the systematic parts of
Martin Luk's TraderLion / The Trader Podcast interview (as summarized in
the user's PDF) into pure scanner functions in
`src/etf_pullback/martin_luk.py`, with unit tests in
`tests/test_martin_luk.py`.

> Research only. The source document itself states it is not financial
> advice, and its headline return figures should be verified against the
> original video. Nothing here places orders.

## What maps to what

| Playbook idea | Implementation |
| --- | --- |
| Read the market through leaders, not the index | `market_health()` — watchlist decay (Leading → Mediocre → Lagging) drives RISK_ON / NEUTRAL / RISK_OFF; optional breadth-vs-benchmark (IWM vs QQQ) check |
| Watchlist classes off 50/150 EMA | `classify_watchlist()` |
| ~80% pullback entries at rising 9/21 EMA, anchored VWAP, prior swing high or gap | `evaluate_pullback_long()` — undercut-and-reclaim or bullish reversal confirmation; EMA convergence/curl flagged |
| Short broken names rallying into falling resistance; first rally into falling 50 EMA is special | `evaluate_rally_short()` |
| Stock / sector / index confluence | `confluence` score (0–100) on every signal |
| Parabolic climax short (extension in ADRs, repeated gap-ups, volume surge, failed final push) | `detect_parabolic_short()` — daily-bar proxy for his intraday trigger |
| Fake-out / UTAD after a parabolic run | `detect_fakeout_short()` — parabolic background + sharp drop + recovery to old high + failure |
| Sell into strength, cover into weakness | `exit_signal()` — extension ≥2.5 ADR, failed push, 9 EMA loss trigger TRIM/EXIT before a deep 21 EMA break |
| ~0.3% risk per trade, ~22% position cap, formula sizing | `size_position()` / `LukConfig` |
| Exposure scales slower than the account; never press in a drawdown | `exposure_plan()` — account doubling raises risk only 0.30% → 0.45%; drawdown/RISK_OFF cuts positions and gross cap |
| Prefer liquid, institutionally-held names | `LukConfig.min_dollar_volume` filter (off by default; set e.g. 100M for US) |

## Deliberate differences from the existing scanner

- **EMA 9/21/50/150** instead of SMA MA20/MA60, matching his charts.
- **0.3% risk** instead of the existing 1% Turtle sizing, and a 22%
  position cap instead of 20%.
- **Short-side signals exist here** (rally short, parabolic, fake-out).
  They are scanner output only: no borrow/locate check, no CN T+1 or
  short-sale eligibility handling, and they are **not** wired into
  `decision.py`'s autonomous ledger, so live behaviour is unchanged.
- ADR uses the **median** daily range so climax bars do not inflate the
  yardstick they are measured against.

## Not implemented

- 1-minute anchored-VWAP intraday triggers (his parabolic entry) — the
  daily proxy requires a failed push closing under the prior low, which
  is later and wider than his real entry.
- Discretionary reads: auction/earnings context, overseas leader
  cross-checks, "last fireworks" judgement, re-entry after stop-out
  (the scanner naturally re-signals if the setup reappears).
- CLI/dashboard integration. Suggested next step: an opt-in
  `etf-scan --playbook martin-luk` report column, backtested before any
  decision-ledger wiring.

## Verify

```bash
uv run pytest tests/test_martin_luk.py -v
```
