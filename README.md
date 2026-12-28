# A 股开源看盘选股助手（手机 PWA 版）

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

一套**零服务器费用、免注册登录、纯 Python 确定性引擎 + 零构建手机端 PWA** 的开源 A 股看盘选股与本地模拟账助手：
- **云端引擎（GitHub Actions + Cloudflare Workers 外部准点触发）**：完全**无固定本金假设**，仅依赖 `requests>=2.31.0`，按北京时间交易日与周末节点自动抓取公开行情与资讯，计算大盘情绪 0–100、四核心指数 MA20/深熊 MA60 趋势门控、东财热门板块四阶段、沪深主板（`60`/`00`）合规候选池与标准化 `1.0000` 公开策略前向模拟净值，生成静态 JSON 并自动部署到 **GitHub Pages**。
- **手机端界面（零构建 ES Module PWA）**：亮色/暗色双主题（A 股红涨绿跌），打开公开链接即可使用；在顶部填写**自己的本金**与券商费率（佣金率、免 5、最多持仓 1 或 2 只、5 大对比基准），浏览器本地实时剔除买不起一手的标的、算出 6 要素条件单，并在本机浏览器 `localStorage` 独立维护私密模拟账本（绝不上传云端，支持 JSON 导入/导出备份）。

> **免责声明**：本项目遵循 MIT 开源协议，仅提供公开行情汇总、规则透明展示与本地模拟计算工具，**不构成任何证券投资建议**。股市有风险，投资交易请独立判断并自担风险。

---

## 1. 手机端功能一览（底部 4 Tab 单手操作）

1. **今日（实时盘面、核心快讯与双引擎操作建议）**：
   - 交易日覆盖 `08:30 盘前`、`09:26 竞价`、`11:35 午盘防骗炮决策`、`14:30 尾盘决策`、`20:30 日终总结`，并叠加盘中与周末快讯定时刷新；如遇数据源故障或返回旧交易日，首页置顶醒目红条 **`[异常]`** 中止推荐，绝不用旧数据顶替。
   - **11:35 午盘 + 14:30 尾盘双引擎协同**：午盘采用更严格的防骗炮微结构门槛（早盘均价线、上影承接、得分与涨停空间），尾盘结合全天量能与板块持续性最终确认，按用户自填本金实时算仓输出 6 要素条件单。
   - 展示大盘情绪仪表盘、涨跌分布、涨停/跌停/炸板状态、当日主线板块（支持展开/收起）以及量化多空打分的核心快讯。
2. **诊股（沪深主板个股 + 场内 ETF 一键诊断）**：
   - 支持按 6 位代码、股票/ETF 名称或拼音首字母即时检索，保留本地查询历史记录并支持一键清空。
   - 自动复用与实盘完全一致的量化规则引擎（支持午盘 6 维与尾盘 5 维切换），清晰呈现大盘开仓大门、硬排雷项、多维打分明细、参考买卖止损位及按当前本金的算仓结果（ETF 自动免收印花税与过户费）。
3. **账本（个人本地模拟账本）**：
   - 买入与退潮卖出由用户手点确认，支持随时追加/转出本金与补录实盘持仓；已有持仓的固定止损、阶梯移动止盈（涨 6% 抬保本、涨 10%/20% 移动锁利）、收盘破 10 日线离场、T+1 解锁、除权除息/送转、一字跌停顺延与全天 1 分钟线按时间顺序撮合支持**跨多日离线自动补算**。
   - **单调防守风控**：正常进攻期单槽允许全仓、双槽单股封顶 65%；相对本轮高点回撤达 8% 预警缩至最多 1 只且总仓与单股双封顶 50%，回撤超 15% 自动暂停新开仓并进入 10 个交易日冷静期（满期且大盘回归进攻期、情绪 ≥50 自动重启，支持人工提前复盘解锁；全程历史最高净值永不重置）。
4. **验证（前向模拟验证 + 本地历史回测）**：
   - **前向模拟验证**：原生 SVG 对比公开策略 `1.0000` 单位净值与 5 大基准（上证指数 / 沪深300 / 深证成指 / 创业板指 / 科创50），展示截断前全期绩效指标、分策略规则版本达标进度（满足 ≥180 自然日、≥120 有效快照与 ≥30 已平仓回合方达「达到最低统计样本门槛」，之前始终标注 `【未验证】`）、严格分钟账缺口提醒与近 60 日历史回看。
   - **历史回测**：基于不可变版本路径 `site/data/backtest/v/<build_id>/<ym>.json`（附 SHA-256 校验与父版本 CAS 防覆盖）按需拉取近 13 个月分片，手机端填任意本金与区间秒级压测；默认采用**次日开盘买卖**作为可执行基准（收盘对照仅作研究参考），并支持展开逐笔/按回合盈亏可视化明细。

**添加到手机桌面（像 App 一样全屏打开）**：
- **iPhone Safari**：打开公开链接 → 点击底部“分享” → 选择“添加到主屏幕”。
- **安卓 Chrome / Edge**：打开公开链接 → 右上角菜单 → 选择“安装应用 / 添加到主屏幕”。

---

## 2. 一键部署（公开仓库 3 步上线）

无需配置邮箱密钥或固定本金变量：
1. **确保仓库为公开（Public）**：在 GitHub 仓库 **Settings → General → Danger Zone** 设为 `Public`（开启免费 GitHub Pages 与 Actions 配额）。
2. **开启 GitHub Pages**：进入 **Settings → Pages → Build and deployment**，将 **Source** 选为 **`GitHub Actions`**。
3. **首次触发**：进入 **Actions → A股开源看盘选股调度与手机端发布 → Run workflow**（默认 `slot: auto`），运行完成后即可通过 `https://<你的用户名>.github.io/<仓库名>/` 打开手机页面。

### 外部精准准点调度（解决 GitHub Actions Cron 延迟）
GitHub Actions 免费 `on: schedule` 队列在高负载时容易延迟。仓库已内置零密钥的 **Cloudflare Workers 外部定时调度器**（[cloudflare/scheduler-worker/](cloudflare/scheduler-worker/)），3 分钟即可实现北京时间准点触发，详见 [外部精准定时配置指南](docs/external_scheduler.md)。

---

## 3. 维护者操作与本机开发验证

- **解除公开前向模拟账 15% 熔断**：在 **Actions → A股开源看盘选股调度与手机端发布 → Run workflow** 勾选 `unlock_public_track: true` 并填写 `unlock_reason`。
- **本机常用开发与校验命令（需 Python 3.12+ 与 Node.js）**：

```powershell
# 1. 安装开发测试依赖并运行全套离线单测（含 Python ↔ Node.js 跨语言对拍）
python -m pip install -r requirements-dev.txt
python -m pytest -q

# 2. 校验前端 JS 语法
node --check site/js/engine.js; node --check site/js/backtest.js; node --check site/js/app.js; node --check site/js/backtest_view.js; node --check site/sw.js

# 3. 实时体检国内公开数据源连通性
python scripts/probe_sources.py --no-save

# 4. 本地单时段演练（无固定本金、不写盘）
python scripts/run_slot.py --slot weekend --dry-run

# 5. 纯 HTTP 重建近 13 个月不可变版本回测分片 + 本地评分前研究库
python scripts/build_backtest_pack.py --full-rebuild --out-dir site/data/backtest --research-dir data/backtest_research --loader http

# 6. 运行离线四格归因、同日时间戳净化前推与四组单变量因子审计（线上权重保持冻结）
python scripts/audit_factors.py

# 7. 本地预览手机端 PWA（浏览器访问 http://127.0.0.1:8080）
python -m http.server 8080 --directory site
```
