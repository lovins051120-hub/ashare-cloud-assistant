# A 股全自动云端看盘选股助手

运行在 **Antigravity 云端（Remote Agents）**，由 Gemini 4 Neon 阅读固定脚本产出的数据与快讯，按北京时间定时分析，通过 **QQ 邮箱（SMTP 465 SSL）** 发送极简手机简报，并将每日历史快照与模拟账户自动提交回本私有仓库。

## 当前进度：Phase 0（云端连通性门禁）

本机 Windows 下已完成：
- 项目骨架与云端自动安装配置（`.agents/environment.json`）
- QQ 邮箱发信模块（`src/ashare/mailer.py` + `scripts/test_mail.py`，凭据仅读环境变量，错误日志自动脱敏）
- 9 类核心数据源双源探针（`scripts/probe_sources.py`，本机实测 18/18 接口全部通过）
- Phase 0 单元测试（`pytest -v` 6/6 通过）

## 下一步：在 Antigravity 云端（Remote Agents）完成 Phase 0 门禁实测

> 本地国内网络能通，不代表 Google 云端海外 IP 能直连国内接口与 `smtp.qq.com:465`。请先在云端测通以下 3 项，通过后再推进 Phase 1–5 开发。

### 1. 推送到你的 GitHub 私有仓库
```bash
git remote add origin <你的GitHub私有仓库地址>
git push -u origin main
```

### 2. 在 Antigravity 云端（Remote）绑定私库并配置环境变量
1. 在 Antigravity App（切换运行环境到 **Remote**）或 [antigravity.google.com](https://antigravity.google.com) 创建云端项目并关联上面的 GitHub 私有仓库。
2. 打开云端项目的 **Project Settings → Environment → Environment variables**，填入：
   - `MAIL_FROM`：你的发件 QQ 邮箱
   - `MAIL_CODE`：QQ 邮箱 SMTP 授权码（切勿写入代码或聊天记录）
   - `MAIL_TO`：你的收件邮箱（可与发件箱相同）

### 3. 在云端会话一键跑完 3 项实测
```bash
# 一键检测：QQ 邮箱发信 + 9 类国内数据源连通性 + git push 权限
python3 scripts/run_phase0_gate.py --source manual

# 然后在云端会话里让 Agent 用 /automation 建一条临时定时任务执行：
# python3 scripts/run_phase0_gate.py --source automation --skip-probes
# 确认手机收到定时测试邮件且 git push 正常后，即可删除临时任务并进入 Phase 1–5
```

3 项全部通过后，即可正式开发 Phase 1（多源抓取与交易日历）→ Phase 2（情绪/板块/选股/买卖点）→ Phase 3（模拟账与15%回撤熔断）→ Phase 4（无未来函数历史回测校准）→ Phase 5（6个北京时间云端定时任务上线）。
