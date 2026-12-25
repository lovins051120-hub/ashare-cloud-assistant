# A 股全自动云端看盘选股助手

运行在 **GitHub Actions 云端（私有仓库免费 2000 分钟/月）**，电脑关机照常按北京时间定时执行，由 100% 纯 Python 确定性脚本与股民大白话模板输出结论（不调用外部大模型 API），通过 **QQ 邮箱（SMTP 465 SSL）** 发送 1–2 屏手机简报，并将每日历史快照与模拟账户自动提交回本私有仓库。

## 当前进度：Phase 2 完成（核心确定性量化引擎与纯脚本大白话模板）

- **Phase 0**：GitHub Actions 云端门禁已全通（QQ 邮箱 465 SSL、9 类国内数据源、`git push` 自动回写）。
- **Phase 1（已完成）**：2027 全年官方交易日历（243 天）、自定义本金配置、全链路脱敏、低频生产数据源适配器（`market.py` / `hot_boards.py` / `risk_news.py` / `etf.py`）。
- **Phase 2（已完成）**：
  - `sentiment.py`：A 股 U 型分时累计成交占比表（含 `11:30–13:00 = 58%` 午休平坦段）+ 大盘情绪 0–100 精确公式（非盘中/收盘时段不强算全天情绪分）。
  - `boards.py`：东财 `BKxxxx` 板块强度 0–100 + 四阶段互斥优先级树（`退潮 > 过热 > 走强 > 刚启动 > 震荡/观察`）+ `hot_history.csv` 防同日自读幂等读写。
  - `screener.py`：两级低频漏斗（观察池与可用现金解耦，满仓/午间照常出观察股）+ 5 维精确打分 + 任意自定义本金整手感知顺序贪心仓位（`A_min = 2875` 元零 1 分钱舍入冲突）+ 止损严格钳位（`-3% ~ -7%`）+ 14:30 实时回撤熔断、盘中条件单同步与 14:45/14:54 双重截止守卫。
  - `reporting.py`：100% 纯 Python 确定性 6 槽位大白话模板 + `180 自然日 & 120 有效快照` 双门禁 `【未验证】` 校验 + 1200 字分节优先级裁剪 + 反 AI 腔拦截。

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
