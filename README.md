# A 股全自动云端看盘选股助手

运行在 **GitHub Actions 云端（私有仓库免费 2000 分钟/月）**，电脑关机照常按北京时间 6 个交易/周末节点自动看盘、选股、跟踪模拟账本并提交历史快照回本私有仓库。全链路 100% 纯 Python 确定性脚本与股民大白话模板（不调用外部大模型 API），通过 **QQ 邮箱（SMTP 465 SSL）** 发送 1–2 屏可读纯文本手机简报（无附件、免 VPN、无需外链）。**本金完全自定义，代码中零默认金额硬编码。**

## 1. 系统全貌（Phase 0–5 全部完成）

- **全自动调度（`.github/workflows/ashare_schedule.yml`）**：6 个标准 UTC Cron 按 `${{ github.event.schedule }}` 精确路由至 `scripts/run_slot.py`：
  - `08:30 盘前`（UTC `25 0 * * 1-5`）：隔夜要闻、上日指数复核、持仓条件单线提醒
  - `09:26 竞价`（UTC `25 1 * * 1-5`）：短等至 `09:25:40`（硬禁 `09:25:15` 前拉数），输出高/低开与前排封单；超 `09:29` 改标“开盘初段快报(竞价延迟)”
  - `11:35 午间`（UTC `35 3 * * 1-5`）：上午情绪分、U 型量能预估、强势/退潮板块与观察股（**午间严禁发买卖指令**）
  - `14:30 尾盘决策`（UTC `25 6 * * 1-5`）：短等至 `14:28:30`，唯一买卖决策节点；前后双重截止复核（超 `14:45` 禁写买单、超 `14:54` 禁写卖单）；先发简报再写入挂单并推送
  - `20:30 收盘总结`（UTC `30 12 * * 1-5`）：除权除息/送转自动调整、持仓停牌显式识别、日线 OHLC + 涨跌停日终撮合、单位净值/回撤与基准超额对比；先推送再发简报
  - `周日 20:00 要闻`（UTC `0 12 * * 0`）：周末重磅快讯与下个交易日关注方向
- **人工账户同步（`.github/workflows/sync_account.yml`）**：9 个表单输入，支持手机网页直接点 `Run workflow` 完成自定义建账（`init`）、份额法出入金（`deposit`/`withdraw`）、实盘持仓同步（`set-position`/`remove-position`）与 15% 回撤熔断人工复盘解锁（`unlock-drawdown`）。
- **核心策略与风控底座**：
  - 只看沪深主板（`60`/`00` 开头），剔除 ST、上市不足 60 个交易日、停牌、低流动性及减持/立案/退市/解禁/预亏雷；目标选 3–5 只，合规不足如实输出 0–2 只，绝不凑数；科创类 ETF（含科创半导体 ETF `588170`）仅放独立参考小栏。
  - 模拟账按自定义动态本金、整手感知顺序贪心仓位、真实佣金（万 5 最低 5 元）+ 过户费（0.001%）+ 卖出印花税（0.05%）+ 滑点与 T+1 结算。
  - 前向快照未同时满 `180` 自然日且 `120` 有效交易日时，自动标注 `【未验证】`；净值相对高点回撤超 15% 自动暂停新买，仅人工复盘解锁恢复。
  - 交易日历（`data/calendar.json`）已覆盖至 `2027-12-31`，到期前 30 天内自动在简报头部提醒续期。

## 2. 上线前首次配置（自定义本金）

1. **检查 Secrets**（仓库 **Settings → Secrets and variables → Actions → Secrets**，Phase 0 已配好）：
   - `MAIL_FROM`、`MAIL_CODE`（16 位 QQ 邮箱 SMTP 授权码）、`MAIL_TO`
2. **设置自定义初始本金**（以下二选一，推荐方式一）：
   - **方式一（推荐）**：进入仓库 **Actions → 模拟账户人工同步 → Run workflow**，`action` 选 `init`，在 `price_or_amount` 填入你的自定义本金（例如 `10000`），点运行即可自动建账并提交 `data/paper_account/state.json`。
   - **方式二**：在 **Settings → Secrets and variables → Actions → Variables** 新建普通变量 `INITIAL_CAPITAL`（例如 `10000`），首次定时任务运行会自动按该金额建账。
3. **手动试跑验证**：进入 **Actions → A股全自动看盘选股调度 → Run workflow**，可先勾选 `dry_run: true` 演练查看日志，确认无误后取消 `dry_run` 实发一封手机邮件验收。

> 提示：两个工作流共享串行锁 `concurrency: ashare-state-write`（GitHub Actions 最多排队 1 个等待任务），请避免在定时节点前后连续多次手动触发 `sync_account.yml`。

## 3. 日常实盘同步指南

当你实际买卖价格或持仓与模拟账不同时，在手机或电脑打开 **Actions → 模拟账户人工同步 → Run workflow**：
- **追加/转出本金**：`action` 选 `deposit` 或 `withdraw`，`price_or_amount` 填金额（份额法记账，不扭曲历史净值曲线）。
- **同步实盘买入/持仓**：`action` 选 `set-position`，填 `code`、`shares`（100 整数倍）、`price_or_amount`（含费成本价）、`buy_date`（`YYYY-MM-DD`）；`stop_loss`/`take_profit` 留空默认 `-5%`/`+8%`；`adjust_cash` 勾选则同步扣减可用现金，不勾选则按份额重锚。
- **同步实盘卖出**：`action` 选 `remove-position`，填 `code` 与 `price_or_amount`（卖出价），系统按真实卖方费率扣费回现金。
- **解除 15% 回撤熔断**：`action` 选 `unlock-drawdown`，在 `note_or_reason` 填写复盘说明。

## 4. 本地开发测试与离线回测命令

```powershell
# 运行全离线单元测试
python -m pip install -r requirements-dev.txt
python -m pytest -v

# 实时体检 9 类国内数据源
python scripts/probe_sources.py --no-save

# 本地单时段演练（不发邮件、不写盘、不推送）
python scripts/run_slot.py --slot close_decision --dry-run --capital 10000

# 本机离线历史交易机制压测与 5 基准对比（不耗 GitHub Actions 配额，绝不覆写 settings.json）
python -m pip install -r requirements-backtest.txt
python scripts/run_backtest.py --capital 10000 --benchmark 000001 --write-report
```
