# 实盘与历史回测同步升级设计：四指数趋势门控、阶梯移动止盈、15% 熔断自动冷静重启与参数展开交互

## 1. 背景与目标（Intent & Why）

用户在真实使用手机端历史回测（`2025-12-26 ~ 2026-12-25`）时暴露出三个核心问题：
1. **15% 回撤熔断永久锁死导致全年大牛市全程空仓**：2026 年 2 月初震荡打穿 15% 熔断后，账户永久锁死 10 个月，致使 2026 年 4–6 月 CPO / 半导体主升浪（科创 50 三个月 `+70%`、创业板 `+34%`、多只主板核心龙头翻倍至 3–4 倍）完全 0 操作。
2. **固定 `+8%` 封顶止盈 + 满 10 日强平 + 缺少大盘趋势闸门**：即便拆掉死锁，旧逻辑在牛市里涨 8% 就被一刀切卖飞、拿满 10 个交易日硬赶下车；而在 2026 下半年大盘单边阴跌期，又仅凭单日情绪 45~82 在弱反抽中满仓接飞刀，导致全年裸跑回撤超过 50%。
3. **「参数设置」折叠栏缺少可点击展开标识**：当前 CSS 隐藏了 `<details>` 原生三角符号且未提供右侧展开/收起按钮，手机端看不出可点击调参数。

**核心目标**：
- 实盘公开验证账（`public_track`）、手机个人模拟账（`localAccount`）与浏览器/Python 历史回测（`backtest`）**100% 同步升级为同一套操作与风控逻辑**，消除“两张皮”。
- 既能顺势参与结构性科技主线牛市并让利润奔跑，又能在全市场熊市阴跌中管住手、并在触发 15% 熔断后按规则冷静重启。
- 手机端参数设置入口一眼可见，持仓保护阶段（初始止损 / 已保本 / 移动止盈 / 高位锁利）与最新条件单价格清晰直白。

**非目标与红线（Non-Goals & Anti-Goals）**：
- **不做参数过拟合**：所有阈值采用朴素、可直接在券商条件单执行的交易常识（20 日均线、6%/10%/20% 阶梯保护、8% 预警缩单只、15% 熔断 10 日冷静期），不靠网格搜索反推美化历史曲线。
- **不破坏选股主线捕捉能力**：实测机械砍掉“偏离 5 日线超 6%”会误杀 CPO/半导体真龙头，因此保留现有主板选股打分与 11:35 午盘微观防陷阱规则。
- **不摘除 `【未验证】` 门禁**：仍严格要求前向实盘满足自然日 `>= 180` 天且有效交易快照 `>= 120` 天。
- **不隐藏真实最大回撤**：冷静期重启时虽然重置**本轮风控周期峰值**（用于下一轮 8%/15% 计算），但全周期 `all_time_peak_unit_nav` 永不重置，展示的“最大回撤”始终反映**全程真实最大回撤**。
- **界面零括号原则**：所有 tab、按钮、下拉选项与表单标签严格不加括号。

---

## 2. 方案对比与决策（Approaches）

针对实盘（公开验证账 & 手机个人模拟账）与历史回测在 15% 回撤熔断后的恢复机制，对比了两种方案：

| 维度 | 方案一：回测冷静重启 + 实盘仅人工解锁 | **方案二（用户已选定）：实盘与回测统一自动冷静重启** |
| :--- | :--- | :--- |
| 历史回测 | 默认 `冷静期重启`（可选 `严格锁死` / `关闭熔断`） | 同左，默认 `冷静期重启`（可选 `严格锁死` / `关闭熔断`） |
| 实盘公开验证账 & 手机模拟账 | 触发 15% 后永久暂停，满 10 日大盘转强时仅弹窗提醒，必须人工点击解锁 | 触发 15% 后暂停新开仓，在收盘结算满 **10 个交易日**且**大盘回归进攻期 + 情绪 `>= 50`** 时自动解锁重启；同时保留手动提前复盘解锁入口与完整审计流水 |
| 权衡 | 实盘更依赖人工值守，开源无人值守的公开验证账若维护者未及时介入仍会长时间躺平 | 实盘与回测口径完全一致，适合无人值守开源项目；通过“8% 预警缩至最多 1 只 + 四指数空头空仓 + 10 日强制冷静 + 真实全程最大回撤披露”控制二次失血风险 |

用户已明确选定 **方案二 + 选 B（允许全仓梭哈 + 50% 弹性分仓）**，同步更新仓库 `AGENTS.md` 硬红线第 6 条，将熔断规则修订为：8% 回撤预警缩至最多 1 只（单只可全仓）+ 15% 回撤自动暂停新买入，进入 10 交易日冷静期并在满足大盘进攻期且情绪 `>= 50` 时自动复盘重启（保留完整审计流水及人工提前复盘解锁能力）。

---

## 3. 核心策略与风控规则详设（前后端 100% 一致）

### 3.1 四指数 20 日均线大盘趋势门控（Market Trend Regime）

- **监控指数**：`000001`（上证指数）、`000300`（沪深 300）、`399006`（创业板指）、`000688`（科创 50）。
  - 选择 4 个核心宽基+成长指数，避免单看上证指数在结构性科技牛市（如 2026 H1 上证 `+3.7%` 而科创 50 `+70%`）中误杀进攻机会，同时在全市场单边熊市中果断停手。
- **因果计算口径（实盘 & 回测完全一致）**：
  - 对每个指数，取**严格早于目标交易日 `T`** 的最近 19 个交易日收盘价，拼接 `T` 日当前价（盘中取实时价，收盘/回测取收盘价），共 20 个点求算术均值 `ma20 = round_half_up(sum(20) / 20, 4)`。
  - 若 `close_T > ma20`（严格大于且 `ma20 > 0`），计为“站上 20 日线”。
  - 统计有效指数中站上 20 日线的数量 `above_count`：
    - `above_count >= 2` → **`attack`（代码 `2`，进攻期）**：允许按账户设定上限开仓（默认最多 2 只）；
    - `above_count == 1` → **`caution`（代码 `1`，偏弱观望）**：3/4 核心指数均处 20 日线下方，**禁止新开仓**，管住手等趋势转强（已有持仓仍正常按止损/移动止盈/10 日线/板块退潮管理）；
    - `above_count == 0` → **`bear`（代码 `0`，退潮空头）**：全线空头，**禁止新开仓**（已有持仓仍正常管理退出）。
  - *(注：回测实测证实 3/4 指数跌破 20 日线的弱势反抽胜率极低，将开仓严格限定在 `above_count >= 2` 的进攻期既可完整覆盖 2026 年 4–6 月 CPO/半导体牛市 `46/60` 个交易日，又避免在弱势单指数反抽中反复挨打。)*
- **实盘数据获取与容错（严格遵守 `AGENTS.md` 第 2 条，绝不用旧数据）**：
  - 在 `scripts/run_slot.py` 的 `midday`、`close_decision`、`afterhours` 时段，复用 `market_src.fetch_daily_kline(secid, limit=35, fqt=0, is_index=True)` 拉取上述 4 个指数的历史日线（东财主源 + 腾讯备源，零新增外部域名）。
  - 剔除 `date >= target_date` 的记录后校验每条至少有 19 根历史 K 线，结合当日已过新鲜度门禁的 `indices[code]["price"]` 计算 `ma20`。
  - 4 个指数中至少成功 3 个才可继续（若成功 3 个则在 `degraded_notes` 记录降级告警，仍按 `>=2 / ==1 / 0` 判定）；若成功 `< 3` 个，在交易时段直接抛出异常发 `[异常]` 红条告警，**绝不静默默认进攻期**。
  - 产出 `market_regime` 结构写入 `latest.json`、`today_feed.json`、`decision_gates` 及 `history/YYYY-MM-DD.json -> eod_settlement.market_regime`（同时在 `eod_settlement` 写入 `sentiment_score` 供手机本地收盘结算使用）。
  - **11:35 午盘与 14:30 尾盘联动**：
    - `bear`（0/4）与 `caution`（1/4）均阻断午盘与尾盘新买入信号，并在 `decision_gates.blocked_reasons` 明确写明原因（如“仅1/4核心指数站上20日线，偏弱观望不开新仓”或“四大指数全线跌破20日线，退潮空头期空仓观望”）；
    - `attack`（>=2/4）放行买入评估；若账户本轮回撤 `>= 8%` 则缩至最多 1 只（单只可全仓，详见 3.3 节）。
- **历史回测数据包存储（零预热截断误差）**：
  - `extract_backtest_pack` 本身已加载 `start_date` 前 90 个自然日预热行情，因此对区间内**每一天**（含首日 `2025-12-26` 及任意子区间如 `近1月` 的第 1 天）都能算出精确的 4 指数 20 日线状态。
  - 在统一 pack 与每个月度分片 `YYYY-MM.json` 中新增整数数组 `"market_regime": [2, 2, 1, 0, ...]`（`2=attack, 1=caution, 0=bear`，单月仅约 40 字节）。
  - 向后兼容兜底：若旧单测合成的极简 pack 缺少 `market_regime` 字段，则回退按 `pack.benchmarks` 现有序列滚动计算（`i >= 19` 用 20 日线，`4 <= i < 19` 用 5 日线，`< 4` 默认 `2`）。
  - `extract_backtest_pack` 仍按情绪区间提取全部合规候选股（不在特征提取阶段因 `bear` 丢弃候选），由撮合内核统一根据 `market_regime` 控制开仓。

### 3.2 初始止损收紧 + 保本与阶梯移动止盈 + 10 日线趋势离场

彻底废除“固定 `+8%` 封顶止盈”与“持仓满 10 个交易日强制平仓”，实盘与回测共用纯函数 `update_trailing_stop`（Python）与 `updateTrailingStop`（JS）：

- **配置项（`config/settings.json -> strategy`）**：
  - `stop_loss_min_pct`: `0.03`
  - `stop_loss_max_pct`: `0.06`（由原 `0.07` 收紧至 `0.06`）
  - `take_profit_mode`: `"trailing"`
  - `breakeven_trigger_pct`: `0.06`（浮盈触发保本）
  - `breakeven_buffer_pct`: `0.002`（保本止损线 = `round_half_up(avg_cost * 1.002, 2)`，覆盖卖出佣金+印花税）
  - `trailing_tier1_trigger_pct`: `0.10`（一档移动止盈触发）
  - `trailing_tier1_drawdown_pct`: `0.07`（从最高价回撤 7%）
  - `trailing_tier1_min_lock_pct`: `0.02`（一档最低锁利 `+2%`）
  - `trailing_tier2_trigger_pct`: `0.20`（二档高位锁利触发）
  - `trailing_tier2_drawdown_pct`: `0.06`（从最高价回撤 6%）
  - `ma10_exit_enabled`: `true`
  - `max_hold_trading_days`: `0`（`0` 表示不设强制持有天数上限）
- **持仓新增字段（实盘 `public_track` / `paper_account` / `localAccount` / 回测统一）**：
  - `peak_price`（JS `peakPrice`）：买入后记录的最高价。
    - 严格因果初始化：尾盘/收盘成交（`close_t`、`close_decision`）初始化为 `max(exec_price, close_p)`（绝不用买入前当天的盘中最高价）；开盘/午盘成交（`open_t1`、`midday`）在当日收盘结算后更新为 `max(exec_price, high_p, close_p)`（其中 `midday` 实盘无精确午后最高价时，收盘结算用 `max(exec_price, close_p)` 保持严格无未来函数）。
    - 除权除息同步折算：`compute_corporate_action_adjustment` 返回 `ex_factor`，同步更新 `peak_price = round_half_up(peak_price * ex_factor, 2)`，防止高送转制造虚假暴涨信号。
    - 旧持仓兼容迁移：若历史已存持仓缺少 `peak_price`，加载时默认取 `max(avg_cost, last_close)` 并按当前 `stop_loss` 反推或初始化 `trailing_stage`。
  - `trailing_stage`（JS `trailingStage`）：`"initial"`（初始止损） | `"breakeven"`（已保本） | `"trailing_1"`（移动止盈） | `"trailing_2"`（高位锁利）。
  - `take_profit`：在 `take_profit_mode == "trailing"` 模式下统一设为 `0.0`（不再触发死止盈卖飞）；前端信号卡用 `breakeven_trigger_price = round_half_up(ref_price * 1.06, 2)` 与简短文案“涨6%抬保本 · 涨10%移动止盈 · 破10日线走”向用户展示规则。
- **每日因果更新顺序（零未来函数）**：
  1. **当日开盘与盘中退出检查**：严格使用**上一交易日收盘已确定的 `stop_loss`**（经当日开盘前除权因子折算）判定跳空低开或盘中触及离场。
  2. **卖出标签与 `trigger_source` 区分**（按触发离场时该持仓所处的 `trailing_stage`）：
     - `"initial"` → `trigger_source = "stop_loss"`，文案 `跳空低开止损` / `盘中触及止损`；
     - `"breakeven"` → `trigger_source = "breakeven_exit"`，文案 `跳空保本离场` / `盘中触及保本线`；
     - `"trailing_1"` / `"trailing_2"` → `trigger_source = "trailing_profit"`，文案 `跳空移动止盈` / `盘中触及移动止盈`。
  3. **趋势破位兜底（MA10）与实盘 60 日跟踪口径**：
     - 回测 Phase B1 与实盘 `20:30` 收盘结算（`public_track` & `settleLocalAccountDay`）：若可卖持仓当日未触发止损/移动止盈、未停牌未一字跌停，且 `ma10 > 0 and close_p < ma10`，按收盘价离场（收盘封跌停则置 `pending_sell_rollover = True` 次日开盘卖出）。
     - 实盘 `14:30 close_decision` 实时卖点提醒：同步检查持仓 `ma10`，若 `live_price < ma10` 则提前给出 `跌破10日线` 卖出提醒。
     - **实盘 `tracked_quotes_lookback_days` 扩展与 `ma10` 零超时获取策略**（确保取消 10 天持仓上限后，手机端 `localAccount` 跨月持仓不断档且 `14:30` 绝不超时撞 `14:45` 截止线）：
       - 将 `config/settings.json -> site.tracked_quotes_lookback_days` 从 `15` 扩展为 **`60`**（与 `history_keep_days = 60` 对齐），确保用户个人模拟账跨月拿住的主升浪牛股可持续获得每日收盘估值、除权与 MA10 跟踪；
       - **`public_track` 持仓股（`0~2` 只）**：在 `midday`、`close_decision`、`afterhours` 强制调用 `fetch_daily_kline(code, limit=15, fqt=1)` 获取精确前复权 `ma10`（与当日不复权现价同坐标系）；若 `public_track` 持仓股拉取 `ma10` 失败，按 `AGENTS.md` 第 2 条判定为 **Fatal `[异常]`（退出码 `2`）**，绝不静默跳过；
       - **当日 Stage 2 `candidates[:15]`**：直接复用 Stage 2 已拉取好的 `ma10`（0 额外网络请求）；
       - **其余 `extra_tracked` 历史候选股（供 `localAccount`）**：优先从本地 `site/data/history/*.json` 的历史 `eod_settlement.quotes_by_code` 提取前 9 日收盘价（遇除权记录按 `ex_factor` 折算）拼接当日现价算 `ma10`（**0 额外网络请求**，`14:30` 零延迟风险）；冷启动阶段不足 9 日收盘价时，仅在 `20:30 afterhours` 做上限 20 只/次的可降级补拉（失败记 `degraded_notes` 并置 `ma10 = 0.0`，不中断结算）。
     - 实盘 `11:35` / `14:30` 原有的“所属板块转入退潮”卖点规则完整保留。
  4. **当日收盘后棘轮上移（仅对收盘仍持有的仓位生效，供下一个交易日使用）**：
     - 更新 `peak_price = max(peak_price, high_p, close_p)`（当日刚尾盘买入的仓位不计入买入前 `high_p`，只用 `max(exec_price, close_p)`）。
     - 计算 `gain = (peak_price / avg_cost) - 1.0`：
       - 若 `gain >= 0.20`：`cand_sl = round_half_up(peak_price * 0.94, 2)`，`stage = "trailing_2"`；
       - 否则若 `gain >= 0.10`：`cand_sl = round_half_up(max(avg_cost * 1.02, peak_price * 0.93), 2)`，`stage = "trailing_1"`；
       - 否则若 `gain >= 0.06`：`cand_sl = round_half_up(avg_cost * 1.002, 2)`，`stage = "breakeven"`；
       - 否则维持原值。
     - 严格单调只升不降：`pos.stop_loss = max(pos.stop_loss, cand_sl)`；`pos.trailing_stage` 只进不退。

### 3.3 弹性分仓允许全仓梭哈 + 8% 预警缩单只 + 15% 熔断自动冷静重启（方案二 + 选 B）

- **配置项（`config/account.json -> risk`）**：
  ```json
  "risk": {
    "elastic_single_lot_max_equity_pct": 0.65,
    "caution_drawdown_pct": 0.08,
    "max_drawdown_pause_pct": 0.15,
    "cooldown_trading_days": 10,
    "resume_min_sentiment": 50.0,
    "resume_require_attack_regime": true
  }
  ```
- **双峰值状态字段（公开验证账、个人模拟账、历史回测完全统一）**：
  - `peak_unit_nav`：本轮风控周期净值高点（用于计算本轮 `current_drawdown_pct` 触发 8% 预警缩单只与 15% 熔断；熔断重启时重置为当前 `unit_nav`）。
  - `all_time_peak_unit_nav`：全程历史最高净值（永不重置，用于计算真实 `global_drawdown_pct` 与回测汇总的 `max_drawdown_pct`，绝不掩盖真实最大回撤）。
  - `buy_paused`（bool）、`pause_trading_days`（int，已冷静交易日数）、`pause_events_count`（int）、`resume_events_count`（int）。
- **有效持仓上限与弹性分仓 / 全仓梭哈公式（开仓决策点通用，Python ↔ JS 100% 一致）**：
  - 已知账户设定上限 `base_max`（`1` 或 `2`）、当日趋势状态 `regime`、当前实时本轮回撤 `live_cycle_dd`、当前熔断模式 `drawdown_mode`（实盘恒为 `"cooldown"`）：
    - 若 `buy_paused` 为真，或 `regime != "attack"`（即 `0/4` 或 `1/4`），或（`drawdown_mode != "off"` 且 `live_cycle_dd > 0.15`）→ **`effective_max_positions = 0`**，禁止新开仓；
    - 否则若 `drawdown_mode != "off"` 且 `live_cycle_dd >= 0.08` → **8% 回撤预警缩单只防守（选 B）**：
      - `effective_max_positions = 1`（最多持有 1 只股票，已有 1 只持仓/挂单则不再加开第 2 只，防止同时两只共振连亏直接打穿 15% 熔断）；
      - **不设 50%/65% 硬预算上限**：单只允许最高 100% 全仓买入（`calc_single_order_size` 按 `remaining_slots = 1` 运行；对应公开验证账 `public_track` 在 8% 防守期该单一槽位权重同步为 `1.00`，保持公私账口径完全一致）。
    - 否则（`attack` 期且 `live_cycle_dd < 0.08`，或 `drawdown_mode == "off"`）→ `effective_max_positions = base_max`：
      - 当 `remaining_slots == 1`（用户设最多 1 只，或双槽已持 1 只仅剩 1 槽）：允许用尽可用现金买最多整手（**允许 100% 全仓梭哈单只**）；
      - 当 `remaining_slots >= 2`（双槽空仓）：目标按 50% 参考分仓，但 **50% 不是死界限**——若按 `budget_split = remaining_cash / remaining_slots`（50%）买不起 1 手或不足 `a_min` 时，先计算买 1 手含费成本 `one_lot_outlay` 与剩余现金 `leftover = remaining_cash - one_lot_outlay`：
        1. **弹性买 1 手且保留第 2 槽**：若 `one_lot_outlay <= total_equity * elastic_single_lot_max_equity_pct`（默认 `65%`）且 `leftover >= a_min`，且 1 手含费满足经济门槛，则买入 1 手并置 **`consolidated = False`**（不提前跳出选股循环，第 2 槽继续用剩余 35%–50% 现金去买第 2 只合规股，彻底消除旧逻辑 55% 买 1 手后直接跳出导致 44% 现金长期闲置的缺陷）；
        2. **允许整仓合并全仓梭哈**：若买 1 手后 `leftover < a_min`（余钱已不够经济地买第 2 只）或 `one_lot_outlay > total_equity * 0.65`，只要全部可用现金 `remaining_cash` 买得起 1 手且满 `a_min`，则按全部可用现金买最多整手并置 **`consolidated = True`**（允许 100% 全仓集中押注单只核心龙头）。
  - **严格因果的实时 `live_cycle_dd` 估值时点（与实盘 `14:30` 对齐，零未来函数）**：
    - **回测 Phase A4（`open_t1`，`T+1` 日 09:30 开盘）**：趋势状态严格沿用 **`T` 日入队时锁定的 `market_regime[T]`**（绝不偷看 `T+1` 日收盘趋势！）；`live_cycle_dd` 基于 Phase A3 开盘退出后的 **`09:30` 开盘权益 `cur_eq_open`** 实时计算——若 `drawdown_mode != "off"` 且 `open_dd > 0.15` 当即拦截开盘买入，若 `>= 0.08` 缩至最多 1 只（单只可全仓）。
    - **回测 Phase B2（`T` 日收盘买入 / `open_t1` 入队）**：趋势状态使用 `market_regime[T]`；`live_cycle_dd` 基于 Phase B1 盘中/收盘退出后的 **`cur_eq`** 实时计算（与实盘 `14:30` 的 `select_public_track_orders` 及 `evaluateUserSignals` 100% 一致）——若 `drawdown_mode != "off"` 且 `live_cycle_dd > 0.15` 当即拦截开仓/入队，随后在 Phase B3 正式置 `buy_paused = True` 并写 `RISK_PAUSE`。
- **收盘结算熔断与冷静重启状态机（严格因果，无未来函数）**：
  - 在 `20:30` 收盘结算 / 回测 Phase B3 完成当日净值核算后执行：
    1. 若结算前 `buy_paused == False`：
       - 若 `drawdown_mode != "off"` 且 `cycle_dd > 0.15`：
         - `buy_paused = True`，`pause_trading_days = 0`，`pause_events_count += 1`，`pause_reason = "净值回撤超15%触发熔断，进入10交易日冷静期"`；
         - 写入审计流水 `side = "RISK_PAUSE"`（触发日当日不计冷静天数，从下一个交易日开始计数）。
    2. 若结算前 `buy_paused == True`：
       - `pause_trading_days += 1`；
       - 若 `drawdown_mode == "cooldown"`（**实盘唯一默认模式，回测默认模式**）：
         - 当同时满足 `pause_trading_days >= 10` 且 `market_regime == "attack"` 且 `sentiment_score >= 50.0`：
           - 自动解锁：**自下一交易日起恢复开仓**（当日无新买入），`buy_paused = False`，`pause_trading_days = 0`，`pause_reason = ""`，`peak_unit_nav = unit_nav`，`current_drawdown_pct = 0.0`，`unlocked_at = trade_date`，`resume_events_count += 1`；
           - 写入审计流水 `side = "RISK_RESUME"`（`冷静满10交易日且大盘回归进攻期，自动重启开仓`）。
  - **人工提前解锁保留**：个人模拟账界面仍保留“手动复盘解锁”按钮（写 `SYNC_AUDIT` 流水，清零 `pause_trading_days` 并重置本轮 `peak_unit_nav`），公开验证账 CLI 仍保留 `--unlock-drawdown`。
  - **回测 3 种风控模式参数（`drawdown_mode`）**：
    - `"cooldown"`（默认，`冷静期重启`：启用 8% 缩单只防守 + 15% 熔断 + 10 日进攻期自动重启）
    - `"lock"`（`严格锁死`：启用 8% 缩单只防守 + 15% 熔断后本区间不再重开）
    - `"off"`（`关闭熔断`：**同时关闭** 8% 缩单只与 15% 熔断，仅保留 4 指数趋势门控，避免峰值永不重置导致全程被 8% 锁死单只）

### 3.4 历史回测月度分片 `carry_over` 无上限持有完备性改造

由于取消了 `max_hold_trading_days = 10` 强平上限，一只强趋势大牛股可能跨 2–3 个月持续持有。`src/ashare/backtest/pack.py` 中的 `split_pack_into_monthly_shards` 同步升级为 **MA10 存活可达性传递算法**：
- 跨月 `carry_over` 格式保持为 `[[code, open_t1_day0_flag], ...]`（向后兼容旧 `[[code, rem_days]]` 读入）：
  - `open_t1_day0_flag = 1` 表示该股在上一月最后一个交易日进入候选池，可能在下月第 1 个交易日（`loc == 0`）通过 `open_t1` 买入（买入当日受 T+1 锁定，不能在 `loc == 0` 卖出）。
- 对月内每只涉及股票（上月结转的 `sloc = 0`，本月新候选的 `sloc = first_cand_loc`），按交易日 `loc` 顺序递推布尔量 `alive`：
  - 初始 `alive = (code in cur_carry)`；
  - 对每个 `loc`：
    - 若 `alive` 且不是 `(loc == 0 and open_t1_day0_flag == 1)`：检查当日行情，若正常交易、非一字跌停、非收盘封跌停且 `raw_ma10 > 0 and close < raw_ma10`，则任何可卖持仓在当日收盘必已无条件离场，置 `alive = False`；
    - 若 `loc` 在本月候选日集合中（当日可 `close_t` 买入且当日 T+1 锁定）或 `loc - 1` 在本月候选日集合中（当日可 `open_t1` 买入且当日 T+1 锁定），置 `alive = True`；
  - 月末若 `alive == True`，则结转至下月 `next_carry`（并记录 `open_t1_day0_flag = 1 if last_loc in clocs else 0`）。
- **完备性保证**：任何本金、任何入场模式、任何熔断模式下，只要持仓在月末尚未触发无条件 MA10 破位退出，其下月全部日线必存在于下月分片中，杜绝 `缺失持仓股行情` 报错；实测 13 个月全量分片仅小幅增容约 10%–15%。
- 升级后需在本地重新全量生成 `site/data/backtest/` 13 个月分片（携带 `market_regime`、新 `carry_over` 及更新后的 `strategy` 元数据），并同步更新 `site/sw.js` 缓存版本号（`SHELL_CACHE` 升至 `v7`，`BACKTEST_CACHE` 升至 `v2`）。

---

## 4. 界面与交互改动（Mobile PWA `site/`）

1. **「参数设置」清晰可展开标识**（`site/js/backtest_view.js`、`site/css/app.css`）：
   - 将 `<details id="backtest-advanced"><summary>` 改为左右两栏的明确可点击按钮条（带浅色底、边框、按下反馈）：
     - 左侧：主标题 `参数设置` + 摘要 `沪深300 · 次日开盘 · 万5 · 免5 · 冷静期重启`；
     - 右侧：醒目状态胶囊——折叠时显示 **`调参数 ▾`**，展开时通过 CSS `details[open]` 自动切换为 **`收起 ▴`**（零闪烁、零括号）。
   - 展开区域新增 **风控熔断** 下拉框：选项为 `冷静期重启` / `严格锁死` / `关闭熔断`（严格无括号）。
   - 回测结果告警条与流水徽章同步升级：展示熔断/重启次数提示，流水里用独立徽章区分 `买入`、`卖出`、`保本`、`移动止盈`、`除权`、`熔断`、`重启`。
2. **「今日」与「持仓」实盘视图同步升级**（`site/js/app.js`、`src/ashare/engine/reporting.py`）：
   - **「今日」情绪卡片**：并列展示 **大盘四指数趋势** 标签（`进攻期 · 3/4站上20日线` / `偏弱观望 · 1/4站上20日线 · 不开新仓` / `退潮空头 · 0/4站上20日线 · 空仓观望`）。
   - **「今日」买入建议卡片**：把原先的“止盈价（+8%）”替换为更直白的 **移动保护规则**（展示初始止损价 + 触发保本价 `涨6%保本 · 涨10%回撤7%止盈 · 破10日线走`）。
   - **「持仓」卡片**：每只持仓清晰展示当前 **保护阶段徽章**（`初始止损` / `已保本` / `移动止盈` / `高位锁利`）、**最新止损价**（供改券商条件单）与 **持仓最高价**；处于 8% 缩单只防守或 15% 冷静期时显示清晰状态提示（含 `已冷静 X/10 交易日` 倒计时）。
   - **「验证」实盘验证卡**：同步展示公开验证账当前的趋势门控状态、保护阶段、全程最大回撤与冷静期倒计时（如触发）。

---

## 5. 测试与验收边界（Verification）

- **跨语言 100% 数值对拍（Python ↔ Node.js）**：
  - 单元测试新增覆盖：4 指数趋势门控（`attack` / `caution` / `bear`）、弹性 50%→65% 分仓与单票全仓合并、8% 缩单只防守、阶梯移动止盈（`+6%` 保本 / `+10%` 回撤 7% / `+20%` 回撤 6% / 除权折算 `peak_price` / 严格因果无未来函数）、15% 熔断 3 种模式（`cooldown` / `lock` / `off`）、跨月无上限持有 `carry_over` 完备性、实盘 `public_track` 与 `settleLocalAccountDay` 自动冷静重启及 MA10 破位退出。
  - 在重生成的真实 13 个月分片上，以多组本金 × 入场模式 × 熔断模式跑 Python ↔ Node.js 逐日逐笔全量对拍，要求零偏差。
- **前端与端到端实测**：
  - 全部 `pytest` + `node --check` 通过；
  - 推送部署 GitHub Pages 后，在 375×812 移动端浏览器核验「参数设置」`调参数 ▾` / `收起 ▴` 交互、`风控熔断` 切换、2025-12-26 ~ 2026-12-25 全年曲线成功参与 2026 上半年 CPO/半导体行情且无控制台报错。

---

## 6. 留给实施阶段自行决定的细节（Left to Builder）

- 具体的 CSS 配色变量值、徽章圆角与字号微调；
- `site_builder.py` / `today_feed.json` 新增字段的内部辅助函数拆分方式；
- 单元测试夹具的具体构造顺序与命名。
