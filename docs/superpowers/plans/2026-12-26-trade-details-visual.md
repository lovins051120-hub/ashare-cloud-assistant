# 历史回测模拟成交明细可视化升级（方向 C）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task using strict RED → GREEN TDD. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Upgrade the mobile PWA backtest trade details to Option C (default round-trip cards + top SVG per-trade PnL bar chart + toggle to raw ledger), remove all `@` formatting across backtest & account tabs, color sell/current prices by gain/loss (A-share red-up/green-down), and display bold `+-XX.XX%` stacked above same-color small `+-amount`.

**Architecture:** Extend both Python (`src/ashare/backtest/engine.py`) and JS (`site/js/backtest.js`) backtest engines identically with round-trip trade metadata (`buy_date`, `buy_price`, `cost_price`, `return_pct`, `hold_trading_days`, `had_corporate_action`, `cash_div_received`) and `open_positions`/`openPositions`. Add a zero-dependency SVG PnL bar chart in `site/js/charts.js`, rebuild the trade details UI in `site/js/backtest_view.js` + `site/css/app.css` + `site/js/app.js`, and bump `site/sw.js` to `ashare-pwa-shell-v9`.

**Tech Stack:** Python 3.11+ (`pytest`), vanilla ES Modules JS (`node --check`, Node.js parity harness), pure SVG, vanilla CSS, GitHub Pages PWA.

**Spec:** [docs/superpowers/specs/2026-12-26-trade-details-visual-design.md](../../docs/superpowers/specs/2026-12-26-trade-details-visual-design.md)

## Global Constraints
- 100% Python ↔ JS numerical parity on all trade fields, return percentages, and open positions (`round_half_up` / `roundHalfUp`).
- Zero changes to stock selection, trend gating, position sizing, trailing stops, fees, or drawdown cooldown calculations.
- Zero external CDN/chart libraries; pure offline SVG supporting both light & dark themes on 375px mobile width with zero horizontal overflow.
- Zero parentheses `(`/`)`/`（`/`）` inside `#backtest-form`, backtest tabs, and new backtest trade-view controls/SVG legends.
- Zero `@` symbols in backtest trade details or account tab pending orders & recent trades.
- Zero hardcoded `6400` and zero banned AI clichés across `site/`.
- Service Worker cache bump: `SHELL_CACHE = "ashare-pwa-shell-v9"` (`BACKTEST_CACHE` remains `"ashare-backtest-pack-v2"`).

## Review Focus
1. **Corporate action (dividend + stock split) during holding**: `return_pct` divides `realized_pnl` by original `entry_cost_total` (not post-dividend shrunk basis); sell price coloring compares against post-ex-div `cost_price` when `had_corporate_action` is true, avoiding green miscoloring on profitable split stocks.
2. **Open positions bought on final day (`hold_trading_days == 0`) or zero closed trades**: `open_positions` still renders cleanly in round-trip view with `当日开仓`, no division by zero, and top PnL bar SVG returns `""` cleanly when `sellTrades.length === 0`.
3. **Extreme SVG bar chart cases (0, 1, all-profit, all-loss, exact 0.00%, 50+ trades)**: `renderTradePnlBarsSvg` produces valid SVG with zero `NaN`/`undefined` and legible bars without overflow.
4. **Legacy localStorage account trades lacking `costPrice`/`returnPct`**: Account tab derives `costBasis = netAmount - realizedPnl` cleanly when positive, falling back gracefully to amount-only when missing/corrupt.
5. **View mode toggle & pagination state**: Switching between `回合复盘` and `逐笔流水` preserves backtest results without re-running simulation, resets/respects expand-all toggle safely, and handles zero-trade intervals cleanly.

---

### Task 1: Python & JS Engine Round-Trip Fields, Open Positions & Local Account Sell Metadata

**Files:**
- Modify: `src/ashare/backtest/engine.py`
- Modify: `site/js/backtest.js`
- Modify: `site/js/engine.js`
- Test: `tests/test_backtest.py`, `tests/test_js_parity.py`

**Interfaces:**
- Produces on every backtest `SELL` trade (Python & JS): `buy_date: str`, `buy_price: float`, `cost_price: float`, `return_pct: float`, `hold_trading_days: int`, `had_corporate_action: bool`, `cash_div_received: float`.
- Produces on backtest return object: Python `res["open_positions"]: list[dict]`, JS `res.openPositions: Array<object>`, each entry `{ code, name, shares, buy_date, buy_price, cost_price, last_close, unrealized_pnl, return_pct, hold_trading_days, trailing_stage, stop_loss, had_corporate_action, cash_div_received }`.
- Produces on local account `SELL` trades (`site/js/engine.js` `applyManualSell` & `settleLocalAccountDay`): `costPrice: number`, `returnPct: number`.

- [ ] **Step 1 (RED): Add failing tests in `tests/test_backtest.py` and `tests/test_js_parity.py`**
  - Test closed `SELL` trades expose exact `buy_date`, `buy_price`, `cost_price`, `return_pct`, `hold_trading_days`, `had_corporate_action`, `cash_div_received` (including corporate-action dividend/split scenario verifying denominator is original `entry_cost_total`).
  - Test open positions at end of range expose `open_positions` / `openPositions` with `unrealized_pnl`, `return_pct`, `hold_trading_days`, `buy_price`, `cost_price`, `last_close`.
  - Test Python ↔ Node.js exact parity on all new `SELL` fields and `open_positions` / `openPositions`, plus local account `applyManualSell` & `settleLocalAccountDay` emitting `costPrice` and `returnPct`.
- [ ] **Step 2: Run targeted pytest to confirm RED failure**
  - Run: `python -m pytest tests/test_backtest.py tests/test_js_parity.py -k "round_trip or open_positions or sell_return_pct" -v`
  - Expected: FAIL (`KeyError` / `AssertionError` on missing new fields).
- [ ] **Step 3 (GREEN): Implement fields identically in `src/ashare/backtest/engine.py`, `site/js/backtest.js`, and `site/js/engine.js`**
  - Track `entry_price`, `entry_cost_total`, `had_corporate_action`, `cash_div_received` on each position upon buy & corporate action adjustment; emit new fields on `SELL` and compute `open_positions` / `openPositions` before returning.
  - Attach `costPrice` and `returnPct` in `applyManualSell` and `settleLocalAccountDay` in `site/js/engine.js`.
- [ ] **Step 4: Run tests to verify GREEN**
  - Run: `python -m pytest tests/test_backtest.py tests/test_js_parity.py -v`
  - Expected: All PASS.

---

### Task 2: Zero-Dependency SVG Per-Trade PnL Bar Chart

**Files:**
- Modify: `site/js/charts.js`
- Test: `tests/test_site_frontend.py`

**Interfaces:**
- Produces: `export function renderTradePnlBarsSvg(sellTrades, options = {})` in `site/js/charts.js` (`options: { darkMode?: boolean }`).

- [ ] **Step 1 (RED): Add failing test `test_trade_pnl_bars_svg_handles_edge_cases` in `tests/test_site_frontend.py`**
  - Exercise 0 trades (`""`), 1 positive trade, 1 negative trade, 0.00% flat trade, all-profit, all-loss, and 50 mixed trades across light & dark modes.
  - Assert valid `<svg>...</svg>`, zero `NaN`/`undefined`, zero parentheses, and summary text (`最高`, `最差`, `盈`, `亏`).
- [ ] **Step 2: Run targeted pytest to confirm RED failure**
  - Run: `python -m pytest tests/test_site_frontend.py -k "trade_pnl_bars" -v`
  - Expected: FAIL (`SyntaxError` / missing export `renderTradePnlBarsSvg`).
- [ ] **Step 3 (GREEN): Implement `renderTradePnlBarsSvg` in `site/js/charts.js`**
  - 360×118 responsive viewBox, top stat header (`最高 +X.XX%`, `最差 -X.XX%`, `盈 N · 亏 M`), adaptive 0% dashed horizontal axis, red upward / green downward bars with crisp min height & adaptive bar gap for 1..N trades.
- [ ] **Step 4: Run tests to verify GREEN**
  - Run: `python -m pytest tests/test_site_frontend.py -k "trade_pnl_bars" -v`
  - Expected: PASS.

---

### Task 3: Option C Visual Trade Details UI, Sell-Price Coloring, Account `@` Cleanup & SW v9

**Files:**
- Modify: `site/css/app.css`
- Modify: `site/js/backtest_view.js`
- Modify: `site/js/app.js`
- Modify: `site/sw.js`
- Test: `tests/test_site_frontend.py`

**Interfaces:**
- Consumes: `renderTradePnlBarsSvg` from `site/js/charts.js`, `openPositions` and new `SELL` fields from `site/js/backtest.js`, `costPrice`/`returnPct` from `site/js/engine.js`.
- Produces: `renderBacktestSubTab` extended with `tradeViewMode = "rounds"` (`"rounds" | "raw"`), DOM hooks `[data-bt-trade-view="rounds"|"raw"]`, `.bt-round-card`, `.bt-pnl-stack`, `.bt-pnl-pct`, `.bt-pnl-amt`, `.bt-pnl-bar`, and zero `@` across `site/js/backtest_view.js` and `site/js/app.js`.

- [ ] **Step 1 (RED): Add failing frontend tests in `tests/test_site_frontend.py`**
  - Update SW version assertions from `ashare-pwa-shell-v8` to `ashare-pwa-shell-v9`.
  - Add `test_option_c_visual_trade_details_and_zero_at_sign` testing:
    - Round-trip view renders SVG bar chart, `[data-bt-trade-view="rounds"]` / `[data-bt-trade-view="raw"]`, stacked same-color `+-XX.XX%` + small `+-amount`, sell price colored `.up` on gain & `.down` on loss, post-ex-div `含除权` tag & cost-based coloring, open position `持仓中` card with colored current price, `RISK_PAUSE` / `RISK_RESUME` banners, magnitude bar `.bt-pnl-bar`, and zero `@`.
    - Raw view renders `买 XX.XX元 · N股` / `卖 <span class="up/down">XX.XX元</span> · N股` + stacked `+-XX.XX%` & small same-color `+-amount`, zero `@`.
    - `site/js/app.js` and `site/js/backtest_view.js` contain zero `股 @ ` strings.
    - `#backtest-form` and trade toggle controls remain strictly zero-parentheses.
- [ ] **Step 2: Run targeted pytest to confirm RED failure**
  - Run: `python -m pytest tests/test_site_frontend.py -k "option_c_visual_trade_details" -v`
  - Expected: FAIL on missing Option C markup & `@` occurrences.
- [ ] **Step 3 (GREEN): Implement CSS, `backtest_view.js`, `app.js`, and `sw.js` (`v9`)**
  - Add compact trade-view switcher, round-trip card, stacked PnL pct + small same-color amount, sell-price gain/loss color classes, and horizontal PnL magnitude bar CSS in `site/css/app.css`.
  - Implement round-trip builder & raw ledger renderer in `site/js/backtest_view.js` with `renderTradePnlBarsSvg`.
  - Wire `state.backtestTradeViewMode` click handler and pass `tradeViewMode` in `site/js/app.js`; update `renderAccountTab()` pending orders & recent trades to remove `@`, color sell price by gain/loss, and show stacked `+-XX.XX%` + small same-color `+-amount` (with legacy `netAmount - realizedPnl` fallback).
  - Bump `SHELL_CACHE` to `"ashare-pwa-shell-v9"` in `site/sw.js`.
- [ ] **Step 4: Run full verification suite & real-data Python ↔ Node.js parity check**
  - Run `python -m pytest -q` and `node --check` on all 7 JS files + full-year real-data parity script.
  - Dispatch a fresh whole-branch code reviewer subagent (`requesting-code-review`), fix any findings, commit cleanly, push to `main`, and run live 375×812 mobile browser QA verifying Pages deployment & every Option C visual element.
