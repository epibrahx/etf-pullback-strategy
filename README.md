# ETF Pullback Strategy Scanner (CN & US)

基于行业数十年长期验证的四个成熟模块拼装而成的 **自上而下（Top-Down）顺势定位 + 个股右侧低吸** 扫描器，同时支持 **A 股 (`CN`)** 与 **美股 (`US`)**。

## 核心策略逻辑（不造新指标）

1. **大势与主战场定位（Dual Momentum + Weinstein Stage 2）**
   - **绝对动量熔断**：扫描宽基指数与核心行业 ETF（A 股 24 只互不重叠高流动性行业 ETF，美股 16 只 SPDR/核心主题 ETF），仅保留站上 `MA60` 且均线走平/向上（或底部 `1.5x` 放量突破箱体）的多头行业。
   - **板块宽度校验（防巨无霸假突破）**：要求 ETF 核心权重股中 **≥ 60%** 同步站上中期/短期均线，剔除单只大象股绑架指数的假板块行情。
   - **相对动量优选**：按 20 日 + 60 日复合动量排序，锁定排名前列的 **Top 4 主战场 ETF**。

2. **穿透选股（O'Neil RS 相对强度）**
   - 穿透主战场 ETF 核心高流动性成分股，只保留涨幅跑赢或同步于所属 ETF 的**领涨龙一/龙二**（买强不买弱），自动剔除近 20 日频繁长上影“画门”标的。

3. **前置低风险买点（放弃追高突破，只做右侧确认的支撑低吸）**
   - **买点 A — 上升趋势回踩 (`PULLBACK_BUY`)**：前期有脱离均线的脉冲放量，近期缩量（回调最低量 ≤ 峰值量 `55%`）回踩至 `MA20` 附近，且**当日收出右侧止跌阳线**。
   - **买点 B — 威科夫弹簧 (`SPRING_BUY`)**：强势股横盘回摸近 25~30 日箱体前低，盘中或前一日短暂刺破前低（`≤ 3.5%` 洗出止损盘），**当日阳线强势收回前低上方**。
   - **观察池 (`WATCH_NEAR_SUPPORT`)**：已缩量贴近 `MA20` 或箱体前低 `3.5%` 以内的强势股，供设置到价提醒、等待尾盘右侧阳线。

4. **海龟“以损定仓”风控（Turtle Risk-Parity Sizing）**
   - 硬止损设在本次回踩/弹簧**局部最低点下方 `1.5%`**；若当前价距硬止损已超 **`7%`**（欧奈尔止损上限），直接放弃追高。
   - 按单笔最大亏损不超过总资金 **`1%`** 倒推建议股数（单票最高封顶 `25%` 仓位），并给出浮盈 `1R` 推保本线的触发价。

---

## 快速使用

```bash
# 安装依赖并运行单测
uv sync
uv run pytest

# 扫描 A 股 + 美股并输出日报至 reports/
uv run etf-scan --market all

# 仅扫描 A 股（指定 50 万本金）或美股（指定 10 万美元本金）
uv run etf-scan --market cn --capital 500000
uv run etf-scan --market us --capital 100000

# 启动零依赖实时 Web 看板（适合托管在 InstaBox 云主机并暴露公网 HTTPS 端口）
uv run etf-scan --serve 8000
```

## GitHub Actions & InstaBox 自动化

- **GitHub Actions 每日定时日报**：`.github/workflows/daily_scan.yml` 在每个交易日 **A 股收盘后 (15:25 CST)** 与 **美股收盘后 (16:30 EST)** 自动运行，将渲染好的信号表写入 Actions **Job Summary** 并归档更新 `reports/latest_cn.md` 与 `reports/latest_us.md`。
- **InstaBox CI / 云端看板**：若已安装 InstaBox GitHub App，可将 workflow 中的 `runs-on: ubuntu-latest` 一行切换为 `runs-on: instabox-medium`；也可在 InstaBox 云沙箱内常驻运行 `uv run etf-scan --serve 8000` 并发布端口随时查看实时看板。

## 文档与 Agent 上下文归档

- [AGENTS.md](./AGENTS.md) — AI Agent 快速接手指南、架构地图与不变量约束
- [docs/SOP.md](./docs/SOP.md) — 《ETF 顺势定位 + 个股回踩低吸》完整实盘 SOP
- [docs/MARTIN_LUK.md](./docs/MARTIN_LUK.md) — Martin Luk playbook 实现说明（`martin_luk.py`：龙头读市、EMA 回调/反弹空、抛物线与假突破、0.3% 风险定仓；仅扫描信号，未接入自动决策账本）
- [docs/CONVERSATION_ARCHIVE.md](./docs/CONVERSATION_ARCHIVE.md) — 策略演进、技术取舍与完整对话决策归档

> **风险提示**：历史统计规律与技术信号不代表未来收益。回踩低吸策略在单边逼空疯牛中存在踏空风险，在快速轮动震荡市或突发跳空低开黑天鹅中可能面临连续止损或超预期滑点，仅供量化研究参考，不构成任何投资建议。
