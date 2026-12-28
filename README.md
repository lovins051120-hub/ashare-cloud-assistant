# A 股开源看盘选股助手（手机 PWA 版）

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

一套**零服务器费用、免注册登录、免审核**的开源 A 股看盘选股与本地模拟账助手：
- **云端引擎（GitHub Actions）**：完全**无固定本金假设**，按北京时间 6 个交易/周末节点自动抓公开行情，计算大盘情绪 0–100、东财热门板块四阶段、沪深主板合规前 15 候选池与标准化 `1.0000` 公开策略验证净值，自动构建公开 JSON 并部署到 **GitHub Pages**。
- **手机端界面（零构建 PWA）**：清爽亮色金融风（红涨绿跌 + 一键暗色模式），任何股民打开公开链接即可看盘，在顶部填入**自己的自定义本金**与券商费率（支持自定义佣金率、免 5 开关、最多持仓 1 或 2 只、5 大对比基准），浏览器本地毫秒级过滤买不起一手的股票、算出买几百股与 6 要素条件单，并维护存在**本机浏览器 `localStorage`** 的私密模拟账本（绝不上传云端，支持一键 JSON 导出/导入备份）。

> **免责声明**：本项目遵循 MIT 开源协议，仅提供公开行情数据汇总、规则透明展示与本地模拟计算工具，**不构成任何证券投资建议**。股市有风险，交易决策请独立判断并自担风险。

---

## 1. 手机端功能一览（底部 4 Tab 单手操作）

1. **今日（实时消息流与操作结论）**：
   - 按北京时间 6 个节点自动更新：`08:30 盘前`、`09:26 竞价`、`11:35 午间（只看不下单）`、`14:30 尾盘决策（唯一买点）`、`20:30 收盘总结`、`周日 20:00 要闻`。
   - 前台每 90 秒自动检测新节点更新并弹出站内刷新提示与未读红点；如遇数据源故障或返回旧日期，首页置顶醒目红条 **`[异常]`** 中止推荐，绝不拿旧数据顶替。
   - 按你的本金实时输出 6 要素条件单（建议股数、参考价、追高上限、止损价、止盈价、放弃条件、大白话理由），支持一键加入今日模拟挂单（过了 `14:45` 或 `20:30` 自动切为预填参数的“补录实盘买入”表单）。
   - 独立 **科创 ETF 参考小栏**（含科创 50 `588000`、科创半导体 `588170`、科创芯片 `588200`、科创 100 `588800`），绝不顶替主板个股。
2. **板块（热门板块与观察股）**：展示东财概念/行业下钻板块四阶段（`刚启动` / `走强` / `过热` / `退潮`）及完整主板观察股清单（列明每只为何未买/还差什么条件）。
3. **账本（个人本地模拟账本）**：
   - 买入与板块退潮卖出由你**手点确认**（不看手机绝不乱记交易）；已有持仓的固定止损/止盈条件单、T+1 解锁、除权除息/送转、一字跌停顺延与 15% 回撤熔断支持**跨多日离线自动补算**。
   - 明确区分停牌持仓与超出 15 日公开跟踪范围的自选股（后者提示手动更新现价或平仓）。
4. **验证（公开模型验证档案）**：原生 SVG 折线图对比公开策略 `1.0000` 单位净值与 5 大基准（上证指数 / 沪深300 / 深证成指 / 创业板指 / 科创50），展示 `【未验证】` 进度（须同时满 180 自然日与 120 有效交易快照）、近 60 日历史回看与只读规则说明书。

**添加到手机桌面（像 App 一样全屏打开）**：
- **iPhone Safari**：打开公开链接 → 点击底部“分享”按钮 → 选择“添加到主屏幕”。
- **安卓 Chrome / Edge**：打开公开链接 → 右上角菜单 → 选择“安装应用 / 添加到主屏幕”。

---

## 2. 一键启用（公开仓库 2 步完成）

如果你是本仓库管理员或 Fork 了一个自己的开源副本，只需两步即可上线公开手机页面（**无需配置任何邮箱密钥或本金变量**）：

1. **确保仓库为公开（Public）**：在 GitHub 仓库 **Settings → General → Danger Zone → Change repository visibility** 设为 `Public`（免费账号开启 GitHub Pages 与无限 Actions 分钟数的必要条件）。
2. **开启 GitHub Pages**：进入 **Settings → Pages → Build and deployment**，将 **Source** 选为 **`GitHub Actions`**。
3. **首次触发**：进入 **Actions → A股开源看盘选股调度与手机端发布 → Run workflow**（默认 `slot: auto` 会按当前北京时间自动匹配最合适时段），点运行后约 1 分钟即可通过 `https://<你的用户名>.github.io/<仓库名>/` 打开手机页面。

### 解决 GitHub Actions 自带 Cron 延迟（推荐 0 元精准定时）
GitHub Actions 免费 `on: schedule` 队列在高负载时可能迟到数小时甚至漏单。仓库已内置零密钥的 **Cloudflare Workers 单 Cron 外部调度器**（[cloudflare/scheduler-worker/](cloudflare/scheduler-worker/)，仅占 1/5 条免费额度），并附 `cron-job.org` 备选配置，3 分钟即可实现北京时间秒级准点刷新，详见：[外部精准定时配置指南](docs/external_scheduler.md)。

### 国内手机免 VPN 稳定访问（可选免费加速）
GitHub Pages 原生 `*.github.io` 在部分国内移动网络下偶有访问波动。如需更稳定的免 VPN 秒开体验，可接入免费 Cloudflare CDN：
1. 准备一个任意域名并托管 DNS 至 Cloudflare（免费计划）。
2. 在 Cloudflare 添加 `CNAME` 记录指向 `<你的用户名>.github.io` 并开启小云朵（Proxied）。
3. 在 GitHub 仓库 **Settings → Pages → Custom domain** 填入该域名并勾选 `Enforce HTTPS` 即可。

---

## 3. 维护者操作与本机开发测试

- **解除公开验证账 15% 熔断**：在 **Actions → A股开源看盘选股调度与手机端发布 → Run workflow** 勾选 `unlock_public_track: true` 并填写 `unlock_reason` 复盘说明即可。
- **本机全套验证命令（含 Python ↔ JavaScript 跨语言对拍单测）**：

```powershell
# 1. 安装开发测试依赖并跑全套离线测试（需本机有 Python 3.12+ 与 Node.js）
python -m pip install -r requirements-dev.txt
python -m pytest -v

# 2. 实时体检 9 类国内数据源连通性
python scripts/probe_sources.py --no-save

# 3. 本地单时段演练（完全无本金、无邮箱、不写盘）
python scripts/run_slot.py --slot weekend --dry-run

# 4. 本地预览手机端 PWA（浏览器访问 http://127.0.0.1:8080）
python -m http.server 8080 --directory site

# 5. 本机离线历史交易机制压测与 5 基准对比（不消耗 GitHub Actions 配额）
python -m pip install -r requirements-backtest.txt
python scripts/run_backtest.py --capital 10000 --benchmark 000001 --write-report
```
