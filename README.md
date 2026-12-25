# A 股全自动云端看盘选股助手

运行在 **GitHub Actions 云端（私有仓库免费 2000 分钟/月）**，电脑关机照常按北京时间定时执行，由 100% 纯 Python 确定性脚本与股民大白话模板输出结论（不调用外部大模型 API），通过 **QQ 邮箱（SMTP 465 SSL）** 发送 1–2 屏手机简报，并将每日历史快照与模拟账户自动提交回本私有仓库。

## 当前进度：Phase 4 完成（本机离线无未来函数回测与交易机制压测）

- **Phase 0–3**：GitHub Actions 云端门禁、2027 交易日历、低频数据源适配器、情绪/板块/自定义本金选股引擎、纯脚本 6 槽位模板、模拟账本与人工同步 CLI 均已上线并测通。
- **Phase 4（已完成）**：
  - `src/ashare/backtest/engine.py` & `scripts/run_backtest.py`：仅在本机离线运行（`requirements-backtest.txt`，断点缓存至 `.gitignore` 的 `data/backtest_cache/`，不耗 Actions 配额）；按月并集拉取沪深全市场（含退市股，不含北交所），不复权撮合 + 标准后复权折算 `raw_ma_equiv` + 除权送转 + `Decimal ROUND_HALF_UP`（含 `2026-07-06` ST 5%→10%）+ T 日收盘与 T+1 日开盘敏感性对照 + 5 基准一键对比，输出 `reports/backtest_calibration.md` 且**绝不自动覆写** `config/settings.json`。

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
