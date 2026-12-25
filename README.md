# A 股全自动云端看盘选股助手

运行在 **GitHub Actions 云端（私有仓库免费 2000 分钟/月）**，电脑关机照常按北京时间定时执行，由 100% 纯 Python 确定性脚本与股民大白话模板输出结论（不调用外部大模型 API），通过 **QQ 邮箱（SMTP 465 SSL）** 发送 1–2 屏手机简报，并将每日历史快照与模拟账户自动提交回本私有仓库。

## 当前进度：Phase 3 完成（模拟账本、日终撮合与人工同步）

- **Phase 0–2**：GitHub Actions 云端门禁、2027 交易日历、低频数据源适配器、情绪/板块四阶段/自定义本金选股引擎与纯脚本 6 槽位大白话模板均已上线并测通。
- **Phase 3（已完成）**：
  - `src/ashare/account/paper.py`：T+1 加载不变量解锁、除权除息/送转自动调整（现金分红入账+送转加股+止损止盈等比缩放防假触发）、持仓停牌显式识别（按上日收盘估值、不报 Fatal）、日线 OHLC+涨跌停池严格先卖后买日终撮合（跌停顺延持久化至 `pending_sell_rollover`、买单按分降序且检查 `close < ma5` 放弃条件、成交价钳位 `[limit_down, limit_up]`）、15% 单位净值回撤熔断人工解锁、份额法出入金与同日幂等写盘。
  - `scripts/sync_account.py`：审计安全的人工同步 CLI（`init`、`deposit`、`withdraw`、`set-position`、`remove-position`、`unlock-drawdown`）。

## 环境变量与自定义本金配置

在私有仓库 **Settings → Secrets and variables → Actions** 中配置：
- **Secrets（机密，严禁写入代码或日志）**：`MAIL_FROM`、`MAIL_CODE`（16 位 QQ 邮箱 SMTP 授权码）、`MAIL_TO`
- **Variables（普通变量，可选）**：`INITIAL_CAPITAL`（自定义初始本金，例如 `10000`；也可通过后续 Phase 3/5 的 `sync_account.yml` 表单 `action=init` 建账）

> 提示：GitHub Actions 串行锁 `concurrency: ashare-state-write` 最多排队 1 个等待任务，请避免在定时节点前后连续多次手动触发 `sync_account.yml`。

## 本地测试命令

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -v
python scripts/probe_sources.py --no-save
```
