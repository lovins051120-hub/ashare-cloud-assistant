# A 股全自动云端看盘选股助手

运行在 **GitHub Actions 云端（私有仓库免费额度）**，电脑关机照常按北京时间定时执行，结果通过 **QQ 邮箱（SMTP 465 SSL）** 发送极简手机简报，并将每日历史快照与模拟账户自动提交回本私有仓库。

## 当前进度：Phase 0（GitHub Actions 云端连通性门禁）

本机 Windows 下已完成：
- 项目骨架、配置文件与单元测试（`pytest -v` 7/7 通过）
- QQ 邮箱发信模块（`src/ashare/mailer.py`，凭据仅读环境变量，错误日志自动脱敏）
- 9 类核心数据源双源探针（`scripts/probe_sources.py`，本机实测 18/18 接口全部通过）
- GitHub Actions 门禁工作流（`.github/workflows/phase0_gate.yml`）

## Phase 0 实测步骤（GitHub Actions）

1. 在本私有仓库的 **Settings → Secrets and variables → Actions** 中添加 3 个密钥（无需 `GH_TOKEN`，Actions 自带写权限）：
   - `MAIL_FROM`：发件 QQ 邮箱
   - `MAIL_CODE`：QQ 邮箱 16 位 SMTP 授权码
   - `MAIL_TO`：收件邮箱
2. 在 **Actions → Phase 0 云端门禁体检** 点击 **Run workflow**，实测：
   - QQ 邮箱 465 SSL 发信（手机免 VPN 收到测试邮件与汇总邮件）
   - 9 类国内行情/热榜/公告/快讯/科创 ETF 在 GitHub 云端的连通性
   - 无人值守 `git push` 回写私有仓库权限
3. 另行验证一次 `schedule` 定时触发发信通过后，正式推进 Phase 1–5 开发。
