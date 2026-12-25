# A 股全自动云端看盘选股助手

运行在 **GitHub Actions 云端（私有仓库免费 2000 分钟/月）**，电脑关机照常按北京时间定时执行，由 100% 纯 Python 确定性脚本与股民大白话模板输出结论（不调用外部大模型 API），通过 **QQ 邮箱（SMTP 465 SSL）** 发送 1–2 屏手机简报，并将每日历史快照与模拟账户自动提交回本私有仓库。

## 当前进度：Phase 1 完成（基础底座与低频多源适配器）

- **Phase 0**：GitHub Actions 云端门禁已全通（QQ 邮箱 465 SSL、9 类国内数据源、`git push` 自动回写）。
- **Phase 1（已完成）**：
  - 补齐 **2027 年全年官方 A 股交易日历**（243 个交易日，覆盖至 `2027-12-31`），`calendar.py` 全部 6 个查日方法越界抛 `CalendarExpiredError`，到期前 30 天持续提醒续期。
  - 修复基础模块：`config.py` 支持**完全自定义本金**（零 `6400` 硬编码）并强校验费率上限；`mailer.py` 与 `http_client.py` 全链路 `***REDACTED***` 脱敏、4xx 不重试、显式关闭 Session、域名级节流；`etf.py` 补齐分钟级时间戳与新鲜度校验。
  - 实现低频生产适配器：`market.py`（5 基准实时行情、上证/深成直取沪深广度与 20 日均额 + 搜狐备源、涨停/跌停/炸板/昨涨池、前复权日线）、`hot_boards.py`（东财 `BKxxxx` 剔元板块排行 + 静态 `fid=f12` 按需下钻 + 同花顺热度加分）、`risk_news.py`（Stage 2 定向 `stock_list` 公告排雷 + 解禁小数 `FREE_RATIO` + 最新报告期业绩预告 + 去重龙虎榜 + 两融 + 分红送转 + 7×24 快讯）。
  - 拆分 `requirements.txt` / `requirements-dev.txt` / `requirements-backtest.txt`，全离线单元测试全部通过。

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
