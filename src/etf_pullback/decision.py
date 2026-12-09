from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any

import pandas as pd

from etf_pullback.strategy import calculate_position


@dataclass
class Position:
    code: str
    name: str
    etf_code: str
    etf_name: str
    entry_date: str
    entry_price: float
    shares: int
    initial_stop: float
    current_stop: float
    breakeven_price: float
    breakeven_moved: bool = False
    half_taken: bool = False
    last_price: float = 0.0
    highest_close: float = 0.0

    @property
    def market_value(self) -> float:
        px = self.last_price if self.last_price > 0 else self.entry_price
        return self.shares * px

    @property
    def unrealized_pnl(self) -> float:
        px = self.last_price if self.last_price > 0 else self.entry_price
        return (px - self.entry_price) * self.shares

    @property
    def unrealized_pnl_pct(self) -> float:
        px = self.last_price if self.last_price > 0 else self.entry_price
        return (px / self.entry_price - 1.0) if self.entry_price > 0 else 0.0


@dataclass
class PortfolioState:
    market: str
    currency: str
    initial_capital: float
    cash: float
    lot_size: int
    last_run_date: str = ""
    realized_pnl: float = 0.0
    positions: list[Position] = field(default_factory=list)

    @property
    def positions_value(self) -> float:
        return sum(p.market_value for p in self.positions)

    @property
    def total_equity(self) -> float:
        return self.cash + self.positions_value


@dataclass(frozen=True)
class DecisionRecord:
    date: str
    market: str
    action: str  # BUY | SELL_STOP | SELL_ETF_EXIT | SELL_MA20 | SELL_CLIMAX_HALF | MOVE_STOP_BE | HOLD | SKIP
    code: str
    name: str
    price: float
    shares: int
    amount: float
    pnl: float
    reason: str
    equity_after: float


@dataclass(frozen=True)
class SmartOrder:
    category: str  # "STOP_LOSS" | "TAKE_PROFIT" | "BUY_TRIGGER" | "BUY_NOW"
    code: str
    name: str
    etf_name: str
    trigger_cond: str
    action_text: str
    shares: int
    amount: float
    linked_risk: str


def load_portfolio(path: Path, market: str, currency: str, capital: float, lot_size: int) -> PortfolioState:
    if not path.exists():
        return PortfolioState(
            market=market.upper(),
            currency=currency,
            initial_capital=capital,
            cash=capital,
            lot_size=lot_size,
        )
    raw = json.loads(path.read_text(encoding="utf-8"))
    positions = [Position(**p) for p in raw.get("positions", [])]
    return PortfolioState(
        market=raw["market"],
        currency=raw["currency"],
        initial_capital=float(raw["initial_capital"]),
        cash=float(raw["cash"]),
        lot_size=int(raw["lot_size"]),
        last_run_date=raw.get("last_run_date", ""),
        realized_pnl=float(raw.get("realized_pnl", 0.0)),
        positions=positions,
    )


def save_portfolio(path: Path, state: PortfolioState) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "market": state.market,
        "currency": state.currency,
        "initial_capital": state.initial_capital,
        "cash": round(state.cash, 2),
        "lot_size": state.lot_size,
        "last_run_date": state.last_run_date,
        "realized_pnl": round(state.realized_pnl, 2),
        "positions": [asdict(p) for p in state.positions],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def append_decisions(path: Path, records: list[DecisionRecord]) -> None:
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")


def load_recent_decisions(path: Path, limit: int = 20) -> list[DecisionRecord]:
    if not path.exists():
        return []
    lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    out: list[DecisionRecord] = []
    for ln in lines[-limit:]:
        out.append(DecisionRecord(**json.loads(ln)))
    out.reverse()
    return out


def _ma(df: pd.DataFrame | None, window: int) -> tuple[float, float] | None:
    if df is None or len(df) < window:
        return None
    close = float(df["close"].iloc[-1])
    ma_val = float(df["close"].iloc[-window:].mean())
    return close, ma_val


def sync_positions_mark_to_market(state: PortfolioState, quotes: dict[str, pd.DataFrame]) -> bool:
    """Refresh held positions' last_price and highest_close against latest market quotes."""
    prices: dict[str, float] = {}
    for pos in state.positions:
        df = quotes.get(pos.code)
        if df is not None and len(df) > 0:
            prices[pos.code] = float(df["close"].iloc[-1])
    return sync_positions_live_prices(state, prices)


def sync_positions_live_prices(state: PortfolioState, live_prices: dict[str, float]) -> bool:
    """Refresh held positions' last_price from a {code: price} snapshot."""
    changed = False
    for pos in state.positions:
        px = live_prices.get(pos.code, 0.0)
        if px > 0 and px != pos.last_price:
            pos.last_price = px
            pos.highest_close = max(pos.highest_close, px)
            changed = True
    return changed


def run_decision_cycle(
    scan_res: Any,
    state_dir: Path,
    force: bool = False,
    max_positions: int = 99,
    max_sector_pct: float = 1.00,
) -> tuple[PortfolioState, list[DecisionRecord]]:
    """Execute daily autonomous exit/stop-management/entry decisions and persist ledger + audit log."""
    mkt = scan_res.market.lower()
    portfolio_path = state_dir / f"portfolio_{mkt}.json"
    decisions_path = state_dir / f"decisions_{mkt}.jsonl"

    lot_size = 100 if scan_res.market == "CN" else 1
    state = load_portfolio(portfolio_path, scan_res.market, scan_res.currency, scan_res.capital, lot_size)
    quotes: dict[str, pd.DataFrame] = getattr(scan_res, "quotes", {}) or {}

    # Idempotent per trading day: never double-trade on same as_of_date, but still mark-to-market latest prices
    if state.last_run_date == scan_res.as_of_date and not force:
        if sync_positions_mark_to_market(state, quotes):
            save_portfolio(portfolio_path, state)
        return state, []
    records: list[DecisionRecord] = []
    surviving: list[Position] = []

    # --- Phase 1: Manage existing positions (Exits & Stop Adjustments first) ---
    for pos in state.positions:
        stock_stats = _ma(quotes.get(pos.code), 20)
        etf_stats = _ma(quotes.get(pos.etf_code), 60)

        if stock_stats is None:
            surviving.append(pos)
            records.append(DecisionRecord(
                scan_res.as_of_date, state.market, "HOLD", pos.code, pos.name,
                pos.last_price or pos.entry_price, pos.shares, pos.market_value, 0.0,
                "行情缺失，维持原止损持有", state.total_equity,
            ))
            continue

        c_now, ma20 = stock_stats
        pos.last_price = c_now
        pos.highest_close = max(pos.highest_close, c_now)

        # 1. Hard stop loss
        if c_now <= pos.current_stop:
            proceeds = pos.shares * c_now
            pnl = (c_now - pos.entry_price) * pos.shares
            state.cash += proceeds
            state.realized_pnl += pnl
            records.append(DecisionRecord(
                scan_res.as_of_date, state.market, "SELL_STOP", pos.code, pos.name,
                c_now, pos.shares, proceeds, pnl,
                f"收盘 {c_now:.2f} 触及止损线 {pos.current_stop:.2f}，无条件清仓", state.total_equity,
            ))
            continue

        # 2. Sector ETF thesis invalidation
        if etf_stats is not None and etf_stats[0] < etf_stats[1]:
            proceeds = pos.shares * c_now
            pnl = (c_now - pos.entry_price) * pos.shares
            state.cash += proceeds
            state.realized_pnl += pnl
            records.append(DecisionRecord(
                scan_res.as_of_date, state.market, "SELL_ETF_EXIT", pos.code, pos.name,
                c_now, pos.shares, proceeds, pnl,
                f"主线 {pos.etf_name} 跌破 MA60 ({etf_stats[0]:.3f} < {etf_stats[1]:.3f})，板块逻辑证伪离场",
                state.total_equity,
            ))
            continue

        # 3. Trailing MA20 trend break (>1% below MA20)
        if c_now < ma20 * 0.99:
            proceeds = pos.shares * c_now
            pnl = (c_now - pos.entry_price) * pos.shares
            state.cash += proceeds
            state.realized_pnl += pnl
            records.append(DecisionRecord(
                scan_res.as_of_date, state.market, "SELL_MA20", pos.code, pos.name,
                c_now, pos.shares, proceeds, pnl,
                f"有效跌破 MA20 ({c_now:.2f} < {ma20:.2f})，移动止盈离场", state.total_equity,
            ))
            continue

        # 4. Climax take-half (+20% above MA20)
        if not pos.half_taken and c_now >= ma20 * 1.20 and pos.shares >= 2 * state.lot_size:
            sell_lots = (pos.shares // state.lot_size) // 2
            sell_shares = sell_lots * state.lot_size
            if sell_shares > 0:
                proceeds = sell_shares * c_now
                pnl = (c_now - pos.entry_price) * sell_shares
                pos.shares -= sell_shares
                pos.half_taken = True
                state.cash += proceeds
                state.realized_pnl += pnl
                records.append(DecisionRecord(
                    scan_res.as_of_date, state.market, "SELL_CLIMAX_HALF", pos.code, pos.name,
                    c_now, sell_shares, proceeds, pnl,
                    f"偏离 MA20 达 {(c_now / ma20 - 1):.1%} (>=20%)，高潮兑现 50% 利润", state.total_equity,
                ))

        # 5. Move stop to breakeven at 1R
        if not pos.breakeven_moved and c_now >= pos.breakeven_price:
            pos.current_stop = max(pos.current_stop, pos.entry_price)
            pos.breakeven_moved = True
            records.append(DecisionRecord(
                scan_res.as_of_date, state.market, "MOVE_STOP_BE", pos.code, pos.name,
                c_now, pos.shares, pos.market_value, 0.0,
                f"浮盈达 1R ({pos.breakeven_price:.2f})，止损上移至成本价 {pos.entry_price:.2f}", state.total_equity,
            ))
        else:
            records.append(DecisionRecord(
                scan_res.as_of_date, state.market, "HOLD", pos.code, pos.name,
                c_now, pos.shares, pos.market_value, 0.0,
                f"趋势保持 (MA20={ma20:.2f}, 止损={pos.current_stop:.2f})", state.total_equity,
            ))

        surviving.append(pos)

    state.positions = surviving

    # --- Phase 2: Evaluate new buy signals ---
    held_codes = {p.code for p in state.positions}
    for sig in scan_res.buy_signals:
        if sig.code in held_codes:
            continue
        if len(state.positions) >= max_positions:
            records.append(DecisionRecord(
                scan_res.as_of_date, state.market, "SKIP", sig.code, sig.name,
                sig.close, 0, 0.0, 0.0, f"持仓数已达上限 ({max_positions} 只)，跳过开仓", state.total_equity,
            ))
            continue

        equity = state.total_equity
        sector_val = sum(p.market_value for p in state.positions if p.etf_code == sig.etf_code)
        room_sector = max(0.0, equity * max_sector_pct - sector_val)
        budget = min(state.cash, room_sector)

        plan = calculate_position(
            entry_price=sig.close,
            local_low=sig.position.local_low,
            capital=equity,
            lot_size=state.lot_size,
        )
        if not plan.valid:
            continue

        target_amount = min(plan.amount, budget)
        lots = int(target_amount // (sig.close * state.lot_size))
        shares = lots * state.lot_size
        if shares <= 0:
            records.append(DecisionRecord(
                scan_res.as_of_date, state.market, "SKIP", sig.code, sig.name,
                sig.close, 0, 0.0, 0.0, "可用现金或行业额度不足一手，跳过开仓", state.total_equity,
            ))
            continue

        cost = shares * sig.close
        state.cash -= cost
        new_pos = Position(
            code=sig.code,
            name=sig.name,
            etf_code=sig.etf_code,
            etf_name=sig.etf_name,
            entry_date=scan_res.as_of_date,
            entry_price=sig.close,
            shares=shares,
            initial_stop=plan.stop_price,
            current_stop=plan.stop_price,
            breakeven_price=plan.breakeven_price,
            last_price=sig.close,
            highest_close=sig.close,
        )
        state.positions.append(new_pos)
        held_codes.add(sig.code)
        stype = "回踩次低点" if sig.signal_type == "PULLBACK_BUY" else "威科夫弹簧"
        records.append(DecisionRecord(
            scan_res.as_of_date, state.market, "BUY", sig.code, sig.name,
            sig.close, shares, cost, 0.0,
            f"{stype}确认 (RS {sig.rs_vs_etf_20d:+.1%})，止损 {plan.stop_price:.2f} (-{plan.stop_pct:.1%})",
            state.total_equity,
        ))

    state.last_run_date = scan_res.as_of_date
    save_portfolio(portfolio_path, state)
    append_decisions(decisions_path, records)
    return state, records


def render_journal_markdown(state: PortfolioState, recent_records: list[DecisionRecord]) -> str:
    cur = state.currency
    unrealized = sum(p.unrealized_pnl for p in state.positions)
    lines = [
        f"# {state.market} 自动决策账本与操作流水 (截至 {state.last_run_date or 'N/A'})",
        "",
        f"- **总权益**：`{cur}{state.total_equity:,.2f}`（初始 `{cur}{state.initial_capital:,.0f}`）",
        f"- **可用现金**：`{cur}{state.cash:,.2f}` | **持仓市值**：`{cur}{state.positions_value:,.2f}`",
        f"- **已实现盈亏**：`{cur}{state.realized_pnl:+,.2f}` | **浮动盈亏**：`{cur}{unrealized:+,.2f}`",
        "",
        "## 当前持仓",
        "",
    ]
    if not state.positions:
        lines.append("_当前空仓。_")
    else:
        lines.extend([
            "| 代码 | 名称 | 主线 ETF | 买入日 | 成本 | 现价 | 股数 | 当前止损 | 1R保本 | 浮盈 |",
            "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for p in state.positions:
            be_tag = "已保本" if p.breakeven_moved else f"{p.breakeven_price:.2f}"
            px = p.last_price if p.last_price > 0 else p.entry_price
            lines.append(
                f"| `{p.code}` | {p.name} | {p.etf_name} | {p.entry_date} | {p.entry_price:.2f} | "
                f"{px:.2f} | {p.shares:,} | {p.current_stop:.2f} | {be_tag} | "
                f"{cur}{p.unrealized_pnl:+,.0f} ({p.unrealized_pnl_pct:+.1%}) |"
            )

    lines.extend(["", "## 最近操作决策流水", ""])
    if not recent_records:
        lines.append("_暂无操作记录。_")
    else:
        lines.extend([
            "| 日期 | 动作 | 代码 | 名称 | 价格 | 股数 | 金额 | 盈亏 | 决策依据 |",
            "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- |",
        ])
        for r in recent_records:
            pnl_str = f"{cur}{r.pnl:+,.0f}" if r.pnl != 0 else "-"
            lines.append(
                f"| {r.date} | `{r.action}` | `{r.code}` | {r.name} | {r.price:.2f} | "
                f"{r.shares:,} | {cur}{r.amount:,.0f} | {pnl_str} | {r.reason} |"
            )
    lines.append("")
    return "\n".join(lines)


def build_smart_orders(scan_res: Any, state: PortfolioState | None) -> list[SmartOrder]:
    """Generate broker-ready conditional order specs (stop-loss, take-profit, and pullback buy triggers)."""
    orders: list[SmartOrder] = []
    quotes: dict[str, pd.DataFrame] = getattr(scan_res, "quotes", {}) or {}
    cur = scan_res.currency
    lot_size = state.lot_size if state else (100 if scan_res.market == "CN" else 1)

    # 1. Protective stop-loss & trailing take-profit orders for held positions
    if state:
        for p in state.positions:
            orders.append(SmartOrder(
                category="STOP_LOSS",
                code=p.code,
                name=p.name,
                etf_name=p.etf_name,
                trigger_cond=f"现价 <= {p.current_stop:.2f}",
                action_text=f"市价/限价全卖 {p.shares:,} 股",
                shares=p.shares,
                amount=p.shares * p.current_stop,
                linked_risk=f"硬止损防守 ({'已保本' if p.breakeven_moved else '初始止损'})",
            ))

            stock_stats = _ma(quotes.get(p.code), 20)
            if stock_stats is not None:
                _, ma20 = stock_stats
                ma20_exit = round(ma20 * 0.99, 2)
                if ma20_exit > p.current_stop:
                    orders.append(SmartOrder(
                        category="TAKE_PROFIT",
                        code=p.code,
                        name=p.name,
                        etf_name=p.etf_name,
                        trigger_cond=f"收盘 < {ma20_exit:.2f} (MA20破位)",
                        action_text=f"趋势止盈全卖 {p.shares:,} 股",
                        shares=p.shares,
                        amount=p.shares * ma20_exit,
                        linked_risk=f"日线 MA20={ma20:.2f} 移动止盈",
                    ))
                if not p.half_taken and p.shares >= 2 * lot_size:
                    half_shares = ((p.shares // lot_size) // 2) * lot_size
                    climax_px = round(ma20 * 1.20, 2)
                    orders.append(SmartOrder(
                        category="TAKE_PROFIT",
                        code=p.code,
                        name=p.name,
                        etf_name=p.etf_name,
                        trigger_cond=f"现价 >= {climax_px:.2f} (+20%高潮)",
                        action_text=f"高潮止盈减半 {half_shares:,} 股",
                        shares=half_shares,
                        amount=half_shares * climax_px,
                        linked_risk="兑现50%利润，余仓沿MA20持有",
                    ))

    # 2. Immediate confirmed buy orders
    held_codes = {p.code for p in state.positions} if state else set()
    for sig in scan_res.buy_signals:
        if sig.code in held_codes or not sig.position.valid:
            continue
        p = sig.position
        orders.append(SmartOrder(
            category="BUY_NOW",
            code=sig.code,
            name=sig.name,
            etf_name=sig.etf_name,
            trigger_cond=f"尾盘确认 (现价 {sig.close:.2f})",
            action_text=f"买入 {p.shares:,} 股 ({cur}{p.amount:,.0f})",
            shares=p.shares,
            amount=p.amount,
            linked_risk=f"成交即挂止损 {p.stop_price:.2f} (-{p.stop_pct:.1%}) · 1R={p.breakeven_price:.2f}",
        ))

    # 3. Pre-staged ambush buy triggers for valid watchlist candidates
    for sig in scan_res.watch_signals:
        if sig.code in held_codes or not sig.position.valid:
            continue
        p = sig.position
        trigger_px = round(max(sig.support_level, sig.m30.ma20 if sig.m30 else sig.support_level) * 1.002, 2)
        orders.append(SmartOrder(
            category="BUY_TRIGGER",
            code=sig.code,
            name=sig.name,
            etf_name=sig.etf_name,
            trigger_cond=f"回踩企稳 >= {trigger_px:.2f} (破 {p.stop_price:.2f} 撤单)",
            action_text=f"条件买入 {p.shares:,} 股 ({cur}{p.amount:,.0f})",
            shares=p.shares,
            amount=p.amount,
            linked_risk=f"挂止损 {p.stop_price:.2f} (-{p.stop_pct:.1%}) · 1R={p.breakeven_price:.2f}",
        ))

    return orders
