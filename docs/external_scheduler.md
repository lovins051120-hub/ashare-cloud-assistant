# 免费外部精准定时触发配置指南（绕开 GitHub Actions Cron 延迟）

GitHub Actions 自带的 `on: schedule` 属于免费共享“尽力而为”队列，在整点及 5 分钟整点附近高负载时，经常出现 **2～6 小时延迟甚至静默丢单**。相比之下，通过 GitHub REST API 触发 `workflow_dispatch` 走的是实时通道，实测通常 **10 秒内启动、90 秒内完成数据抓取并发布到 GitHub Pages**。

本指南提供两套 **0 服务器费用、0 密钥入库** 的外部精准定时方案，推荐首选 **Cloudflare Workers**（1 条 `*/5 * * * *` 定时全覆盖全部 12 个节点 + 周日回测包），仓库内自带的 `on: schedule` 仍保留作为二级兜底（配合同日快照幂等防重，绝不重复覆盖）。

> **安全红线**：你在下方创建的 GitHub Token 仅保存在你自己的 Cloudflare Secret 或 cron-job.org 账号内，**严禁写入本开源仓库的任何代码、配置文件或提交记录中**。本工具仅提供公开行情汇总与本地模拟计算，**不构成任何证券投资建议**。

---

## 第一步：创建最小权限 GitHub Token（Fine-Grained PAT）

1. 登录 GitHub，进入 **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**。
2. 填写：
   - **Token name**：`ashare-cloud-scheduler`
   - **Expiration**：按需选择（例如 90 天或 1 年，到期前按提醒续期即可）
   - **Repository access**：选 **`Only select repositories`**，只勾选你的本仓库（例如 `ashare-cloud-assistant`）
   - **Permissions → Repository permissions**：
     - **`Actions`**：选 **`Read and write`**（仅此一项用于触发 `workflow_dispatch`）
     - 其他权限全部保持 **`No access`**
3. 点击 **Generate token**，立刻复制保存（以 `github_pat_` 开头，关闭页面后无法再次查看）。

---

## 第二步（推荐）：Cloudflare Workers 一键精准调度（0 元，仅占 1/5 条 Cron 额度）

仓库已内置零依赖、通过 Node 单测的 Cloudflare Worker 代码：
- 配置文件：[cloudflare/scheduler-worker/wrangler.toml](../cloudflare/scheduler-worker/wrangler.toml)
- 调度脚本：[cloudflare/scheduler-worker/src/index.js](../cloudflare/scheduler-worker/src/index.js)

它只占用 **1 条 Cron 额度**（`*/5 * * * *`，Cloudflare 免费版全账号上限 5 条；每天仅执行 288 次，远低于免费版 10 万次/天额度），按严格北京时间（`UTC+8`）精准触发以下全部节点：

| 北京时间 | 星期 | 触发工作流 | 传入参数 | 用途 |
| :--- | :--- | :--- | :--- | :--- |
| `08:25` | 周一至周五 | `ashare_schedule.yml` | `slot: "premarket"` | 08:30 盘前准备（法定节假日自动转刷快讯） |
| `09:25` | 周一至周五 | `ashare_schedule.yml` | `slot: "auction"` | 09:26 竞价观察 |
| `10:15` | 周一至周五 | `ashare_schedule.yml` | `slot: "news_refresh_intraday"` | 早盘核心快讯量化更新 |
| `11:35` | 周一至周五 | `ashare_schedule.yml` | `slot: "midday"` | 午间复盘与午盘决策 |
| `13:30` | 周一至周五 | `ashare_schedule.yml` | `slot: "news_refresh_intraday"` | 午后核心快讯量化更新 |
| `14:25` | 周一至周五 | `ashare_schedule.yml` | `slot: "close_decision"` | 14:30 尾盘决策 |
| `20:30` | 周一至周五 | `ashare_schedule.yml` | `slot: "afterhours"` | 收盘总结与净值结算（节假日自动转刷快讯） |
| `20:00` | 周日 | `ashare_schedule.yml` | `slot: "weekend"` | 周日要闻与下周关注 |
| `09:00 / 13:00 / 17:00 / 21:00` | 周六、周日 | `ashare_schedule.yml` | `slot: "news_refresh"` | 周末核心快讯量化分析 |
| `21:05` | 周日 | `backtest_pack_weekly.yml` | `incremental: "true"` | 周度按月历史回测分片滚动更新（错开 21:00 快讯 5 分钟） |

### 方式 2A：命令行 30 秒部署（本机已装 Node.js）

如果你 Fork 了仓库，先将 `cloudflare/scheduler-worker/wrangler.toml` 中的 `GITHUB_OWNER` 与 `GITHUB_REPO` 改成自己的 GitHub 用户名和仓库名（不要动 Token），然后在仓库根目录执行：

```powershell
cd cloudflare/scheduler-worker
npx wrangler login
npx wrangler secret put GITHUB_TOKEN
npx wrangler deploy
```

> `npx wrangler secret put GITHUB_TOKEN` 会提示你在终端里粘贴第一步生成的 `github_pat_...`（不会落盘到任何本地文件），随后 `npx wrangler deploy` 会把 Worker 和 `*/5 * * * *` 定时器直接部署上线。

### 方式 2B：纯网页免命令行部署（3 分钟）

1. 注册并登录 [Cloudflare Dashboard](https://dash.cloudflare.com/)（免费版，无需绑卡）。
2. 左侧菜单进入 **Compute (Workers) → Workers & Pages → Create → Create Worker**，名字填 `ashare-cloud-scheduler`，先点 **Deploy**。
3. 点右上角 **Edit code**，将仓库中 [cloudflare/scheduler-worker/src/index.js](../cloudflare/scheduler-worker/src/index.js) 的全文复制覆盖进去，点 **Deploy**。
4. 返回该 Worker 的 **Settings**：
   - **Variables and Secrets → Add**：
     - Text：`GITHUB_OWNER` = 你的 GitHub 用户名（如 `lovins051120-hub`）
     - Text：`GITHUB_REPO` = 你的仓库名（如 `ashare-cloud-assistant`）
     - Text：`GITHUB_REF` = `main`
     - **Secret（务必勾选 Encrypt / Secret）**：`GITHUB_TOKEN` = 第一步复制的 `github_pat_...`
   - **Triggers → Cron Triggers → Add Cron Trigger**：
     - 填入 `*/5 * * * *`，点 **Add Trigger**（新建或修改后 Cloudflare 通常几分钟内全球生效，最长 15 分钟）。

---

## 第三步（备选）：cron-job.org 纯网页配置（不装任何 CLI）

如果不想用 Cloudflare，也可以使用免费的 [cron-job.org](https://cron-job.org/)（支持直接选 `Asia/Shanghai` 北京时间）。由于本仓库的 `ashare_schedule.yml` 已支持 `slot: "auto"` 按当前北京时间自动匹配时段，你可以用极少的任务覆盖全天：

- **URL**：`https://api.github.com/repos/<你的用户名>/<你的仓库名>/actions/workflows/ashare_schedule.yml/dispatches`
- **Request method**：`POST`
- **Headers**（在 Advanced 中添加）：
  - `Accept`: `application/vnd.github+json`
  - `Authorization`: `Bearer <你的 github_pat_...>`
  - `X-GitHub-Api-Version`: `2022-11-28`
  - `Content-Type`: `application/json`
  - `User-Agent`: `ashare-cron-job`
- **Request body**：`{"ref":"main","inputs":{"slot":"auto"}}`
- **Timezone**：`Asia/Shanghai`

按北京时间建 5 条任务（共用上面同一套 URL / Headers / Body）：
1. 周一至周五 `08:25`、`09:25`、`14:25`（盘前 / 竞价 / 尾盘决策）
2. 周一至周五 `10:15`（早盘快讯）
3. 周一至周五 `11:35`（午间复盘）
4. 周一至周五 `13:30`、`20:30`（午后快讯 / 收盘总结）
5. 周六、周日 `09:00`、`13:00`、`17:00`、`20:00`（周日自动走要闻，周六自动刷快讯）、`21:00`

> 说明：工作日若遇法定节假日，`slot: "auto"` 会自动安全降级为仅刷新快讯（不生成交易快照）；周日 `20:00` 要闻的自动识别窗口为 `19:30–20:44`，建议周日 `20:00` 准点触发。

另外再建 1 条周日 `21:05` 的回测分片任务：
- **URL**：`https://api.github.com/repos/<你的用户名>/<你的仓库名>/actions/workflows/backtest_pack_weekly.yml/dispatches`
- **Request body**：`{"ref":"main","inputs":{"incremental":"true"}}`

---

## 第四步：如何确认已经准点生效

1. 等待下一个最近的 5 分钟触发点（例如交易日 `13:30` 或 `14:25`）。
2. 打开你仓库的 **GitHub → Actions** 页面：
   - 看到新运行的事件来源显示 **`manually run` / `workflow_dispatch`**，且创建时间与北京时间节点误差在 **1 分钟以内**，即说明外部精准定时已完全接管。
3. 在 Cloudflare Worker 的 **Logs / Real-time Logs** 中也能看到类似 `{"event":"dispatch_ok","bjTime":"...","status":204}` 的结构化日志（日志中绝不会打印 Token）。
