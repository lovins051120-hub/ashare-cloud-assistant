# 四指数趋势门控、阶梯移动止盈、弹性分仓与冷静重启 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Synchronously upgrade live public verification (`public_track`), mobile browser paper ledger (`localAccount`), Python/JS historical backtest (`backtest`), and mobile PWA UI (`site/`) with 4-index MA20 trend gating, elastic 50%→65% / all-in single-stock sizing (选 B), causal trailing stop/take-profit + MA10 exit, 8% single-slot defense + 15% cooldown auto-restart (方案二), and an unmistakable `参数设置` expand/collapse control.

**Architecture:** All decision rules, sizing math, trailing-stop ratchets, and drawdown cooldown transitions live as pure deterministic functions mirrored 1:1 between Python (`src/ashare/`) and browser ES modules (`site/js/`), verified by cross-language Node.js parity tests. Live slots compute 4-index MA20 regime and zero-timeout 60-day `ma10` quotes into static JSON feeds, while historical backtesting precomputes `market_regime` and MA10-survival `carry_over` into monthly shards under `site/data/backtest/`.

**Tech Stack:** Python 3.11+ (`pytest`, `Decimal` `ROUND_HALF_UP`), vanilla ES modules (`site/js/*.js`, Node.js parity runner), GitHub Actions + GitHub Pages zero-build PWA.

**Spec:** `docs/superpowers/specs/2026-12-26-trend-trailing-cooldown-design.md`

## Global Constraints

- Hard Red Lines (`AGENTS.md`): zero secrets/credentials or privacy uploads; never use stale or fabricated data on errors (emit `[异常]` alert + exit code `2`); Main Board `60`/`00` only (STAR ETFs in separate reference panel only); 100% Python ↔ JS numerical parity; keep `【未验证】` until `>= 180` calendar days and `>= 120` trading snapshots.
- Zero AI clichés (`综上所述`, `值得注意的是`, `总体来看`, `赋能`, `生态闭环`) in user-facing copy; A-share red-up / green-down; keep non-investment-advice disclaimer.
- Zero parentheses on mobile UI tabs, buttons, dropdown options, and form labels.
- Strict causality (zero lookahead): `stop_loss` ratchets only at EOD for the next trading day; `open_t1` uses Day `T`'s queued `market_regime[T]` and Day `T+1` 09:30 open equity; `close_t` initializes `peak_price = max(exec_price, close_p)` without pre-buy intraday `high`; cooldown unlock takes effect on the next trading day; `all_time_peak_unit_nav` never resets.
- Service Worker cache version bump: `SHELL_CACHE = "ashare-pwa-shell-v7"` and `BACKTEST_CACHE = "ashare-backtest-pack-v2"` (and `app.js` cache pruning must match `"ashare-backtest-pack-v2"`).

## Review Focus

- Legacy `localAccount` / `public_track` holdings loaded without `peak_price`, `trailing_stage`, `all_time_peak_unit_nav`, or `pause_trading_days` must migrate cleanly without `NaN` or unintended stop-outs (pinned in Task 3).
- Stock splits / dividends on a winning trailing position must scale `peak_price` by `ex_factor` alongside `stop_loss`, preventing bogus high-water-mark stop-outs on ex-dividend open (pinned in Task 2 & Task 5).
- `close_t` buy day must not leak pre-buy intraday `high` into `peak_price`, and `open_t1` Day `T+1` must evaluate Day `T` regime + 09:30 open equity `live_cycle_dd` rather than Day `T+1` closing regime (pinned in Task 5).
- Elastic 2-slot sizing (`50% < 1-lot <= 65%` of equity with leftover `>= a_min`) must buy 1 lot with `consolidated = False` so slot #2 stays open; leftover `< a_min` or `1-lot > 65%` must allow full-cash consolidation with `consolidated = True` (pinned in Task 2).
- 15% drawdown pause trigger day counts as `pause_trading_days = 0`, refuses auto-unlock during `caution`/`bear` or `sentiment < 50`, unlocks only for the NEXT trading day once all conditions hold, and preserves true global `max_drawdown_pct` from `all_time_peak_unit_nav` (pinned in Task 3 & Task 5).

---

### Task 1: Rules & Configuration Baseline

**Files:**
- Modify: `AGENTS.md`
- Modify: `config/settings.json`
- Modify: `config/account.json`
- Test: `tests/test_engine.py`

**Interfaces:**
- Produces:
  - `config/settings.json -> strategy`: `market_regime_indices: ["000001","000300","399006","000688"]`, `market_regime_ma_window: 20`, `market_regime_attack_min_above: 2`, `stop_loss_min_pct: 0.03`, `stop_loss_max_pct: 0.06`, `take_profit_mode: "trailing"`, `take_profit_pct: 0.0`, `breakeven_trigger_pct: 0.06`, `breakeven_buffer_pct: 0.002`, `trailing_tier1_trigger_pct: 0.10`, `trailing_tier1_drawdown_pct: 0.07`, `trailing_tier1_min_lock_pct: 0.02`, `trailing_tier2_trigger_pct: 0.20`, `trailing_tier2_drawdown_pct: 0.06`, `ma10_exit_enabled: true`, `max_hold_trading_days: 0`.
  - `config/settings.json -> site`: `tracked_quotes_lookback_days: 60`.
  - `config/account.json -> risk`: `elastic_single_lot_max_equity_pct: 0.65`, `caution_drawdown_pct: 0.08`, `max_drawdown_pause_pct: 0.15`, `cooldown_trading_days: 10`, `resume_min_sentiment: 50.0`, `resume_require_attack_regime: true`.

- [ ] **Step 1: Write failing config contract test in `tests/test_engine.py`**
  Assert `load_settings()["strategy"]` and `load_settings()["site"]` and `load_account_config()["risk"]` expose every exact value listed above.
- [ ] **Step 2: Run test to verify it fails**
  Run: `python -m pytest tests/test_engine.py -k "test_updated_strategy_and_risk_config" -v`
  Expected: FAIL on missing keys / old values (`0.07`, `15`).
- [ ] **Step 3: Update `AGENTS.md` Rule 6, `config/settings.json`, and `config/account.json`**
  Update Rule 6 in `AGENTS.md` to reflect 方案二 + 选 B (8% single-slot defense + 15% drawdown pause with 10-trading-day cooldown auto-restart on attack regime + sentiment >= 50, preserving immutable all-time peak drawdown and manual unlock). Update JSON configs with exact values above.
- [ ] **Step 4: Run test to verify it passes**
  Run: `python -m pytest tests/test_engine.py -k "test_updated_strategy_and_risk_config" -v`
  Expected: PASS.
- [ ] **Step 5: Commit**
  Commit `AGENTS.md`, `config/settings.json`, `config/account.json`, `tests/test_engine.py`.

---

### Task 2: Shared Pure Quant, Elastic Sizing & Trailing Stop Primitives (Python ↔ JS)

**Files:**
- Modify: `src/ashare/engine/screener.py`
- Modify: `src/ashare/backtest/engine.py`
- Modify: `site/js/engine.js`
- Test: `tests/test_engine.py`, `tests/test_js_parity.py`

**Interfaces:**
- Consumes: Task 1 config schemas.
- Produces (exact mirrored Python ↔ JS signatures):
  - `compute_market_regime(index_ma_inputs: Mapping[str, Mapping[str, Any]], *, attack_min_above: int = 2) -> dict[str, Any]` ↔ `computeMarketRegime(indexMaInputs, { attackMinAbove = 2 } = {})`:
    - Input per index code (`000001`, `000300`, `399006`, `000688`): `{"prior_closes": list[float] (len>=19), "current_close": float}`.
    - Computes `ma20 = round_half_up((sum(prior[-19:]) + current_close) / 20, 4)`, `above = current_close > ma20 and ma20 > 0`.
    - Returns `{"regime": "attack"|"caution"|"bear", "regime_code": 2|1|0, "above_count": int, "total_count": int, "label": str, "details": dict}`.
  - `resolve_effective_max_positions(*, base_max_positions: int, regime: str, live_cycle_dd: float, buy_paused: bool, drawdown_mode: str = "cooldown", risk_cfg: Mapping[str, Any] | None = None) -> dict[str, Any]` ↔ `resolveEffectiveMaxPositions({ baseMaxPositions, regime, liveCycleDd, buyPaused, drawdownMode = "cooldown", riskCfg = {} })`:
    - Returns `{"effective_max_positions": int, "defensive_single_slot": bool, "blocked_reason": str}`.
    - Rules (选 B): `buy_paused` or `regime != "attack"` or (`drawdown_mode != "off"` and `live_cycle_dd > max_dd`) → `0`; `drawdown_mode != "off"` and `live_cycle_dd >= caution_dd` (0.08) → `1` with `defensive_single_slot = True` (NO 50% budget cap); else `base_max_positions`.
  - `calc_single_order_size(...)` ↔ `calcSingleOrderSize(...)`:
    - When `remaining_slots > 1` and `budget_split` gives `< lot_size` or `gross_ref < a_min`:
      1. Compute 1-lot buffered cost `one_lot_cash_needed` and `leftover = round_half_up(remaining_cash - one_lot_cash_needed, 2)`, `one_lot_gross_ref = round_half_up(lot_size * ref_price, 2)`.
      2. Elastic 2-slot preservation: if `one_lot_cash_needed <= total_equity * elastic_pct + 1e-9` (0.65) AND `leftover >= a_min` AND (`roundtrip_fee_pct(one_lot_gross_ref, fees_cfg) <= f_max + 1e-12` or `total_equity < a_min`), allocate `shares = lot_size` with `consolidated = False`.
      3. Else if `remaining_cash >= a_min` or `total_equity < a_min`: consolidate to `max_affordable_lots(p_buf, remaining_cash, fees_cfg, lot_size=lot_size)` with `consolidated = True` (full-cash single-stock all-in allowed).
  - `calc_trade_levels(...)` ↔ `calcTradeLevels(...)`:
    - Tightens `stop_loss_max_pct` default to `0.06`.
    - When `strategy_cfg.get("take_profit_mode", "trailing") == "trailing"` (or `take_profit_pct <= 0`), returns `take_profit = 0.0` and `breakeven_trigger_price = round_half_up(ref_price * (1.0 + breakeven_trigger_pct), 2)`.
  - `update_trailing_stop(*, avg_cost: float, peak_price: float, current_stop_loss: float, current_stage: str = "initial", strategy_cfg: Mapping[str, Any] | None = None) -> dict[str, Any]` ↔ `updateTrailingStop({ avgCost, peakPrice, currentStopLoss, currentStage = "initial", strategyCfg = {} })`:
    - Pure monotonic ratchet: `gain = peak_price / avg_cost - 1.0`. Tiers: `>= 0.20` → `trailing_2` (`peak * 0.94`); `>= 0.10` → `trailing_1` (`max(avg_cost * 1.02, peak * 0.93)`); `>= 0.06` → `breakeven` (`avg_cost * 1.002`). Returns `{"stop_loss": max(current_stop_loss, cand_sl), "trailing_stage": max_stage, "ratcheted": bool}`.
  - `classify_stop_exit(trailing_stage: str, *, is_gap_open: bool = False) -> tuple[str, str]` ↔ `classifyStopExit(trailingStage, { isGapOpen = false } = {})`:
    - `"initial"` → `("stop_loss", "跳空低开止损" / "盘中触及止损")`
    - `"breakeven"` → `("breakeven_exit", "跳空保本离场" / "盘中触及保本线")`
    - `"trailing_1"` / `"trailing_2"` → `("trailing_profit", "跳空移动止盈" / "盘中触及移动止盈")`
  - `compute_corporate_action_adjustment(..., peak_price: float = 0.0)` ↔ `computeCorporateActionAdjustment({ ..., peakPrice = 0 })`:
    - Scales `new_peak_price = round_half_up(peak_price * ex_factor, 2)` when `peak_price > 0`.

- [ ] **Step 1: Write failing unit & parity tests in `tests/test_engine.py` and `tests/test_js_parity.py`**
  Cover: 4-index regime (4/4, 2/4 attack, 1/4 caution, 0/4 bear, strict `>` MA20); elastic 2-slot (`55.6%` 1-lot on `18888` keeps `consolidated=False` + leftover `>= a_min`, while `70%` or leftover `< a_min` sets `consolidated=True` full-cash all-in); `resolve_effective_max_positions` for `cooldown`/`lock`/`off` at `dd = 0.05, 0.08, 0.151`; `update_trailing_stop` across `initial`/`breakeven`/`trailing_1`/`trailing_2` + monotonic never-lowers invariant; `compute_corporate_action_adjustment` scaling `peak_price` on 10-for-10 split; cross-language JS parity via Node.js.
- [ ] **Step 2: Run tests to verify RED**
  Run: `python -m pytest tests/test_engine.py tests/test_js_parity.py -k "regime or elastic or trailing or effective_max or peak_price" -v`
  Expected: FAIL (`ImportError` / assertion failures).
- [ ] **Step 3: Implement mirrored primitives in `src/ashare/engine/screener.py`, `src/ashare/backtest/engine.py`, and `site/js/engine.js`**
  Also update `DEFAULT_ACCOUNT_CFG` and `buildEffectiveAccountCfg` / `build_effective_account_cfg` to propagate `risk` fields (`elastic_single_lot_max_equity_pct`, `caution_drawdown_pct`, `max_drawdown_pause_pct`, `cooldown_trading_days`, `resume_min_sentiment`, `resume_require_attack_regime`).
- [ ] **Step 4: Run tests to verify GREEN**
  Run: `python -m pytest tests/test_engine.py tests/test_js_parity.py -v`
  Expected: PASS (all old + new tests).
- [ ] **Step 5: Commit**
  Commit `src/ashare/engine/screener.py`, `src/ashare/backtest/engine.py`, `site/js/engine.js`, `tests/test_engine.py`, `tests/test_js_parity.py`.

---

### Task 3: Live Decision Signals & Paper / Public / Local Ledgers (Python ↔ JS)

**Files:**
- Modify: `src/ashare/engine/screener.py`
- Modify: `src/ashare/account/paper.py`
- Modify: `site/js/engine.js`
- Test: `tests/test_paper_account.py`, `tests/test_engine.py`, `tests/test_js_parity.py`

**Interfaces:**
- Consumes: Task 2 pure helpers (`resolve_effective_max_positions`, `update_trailing_stop`, `classify_stop_exit`, `compute_corporate_action_adjustment`).
- Produces:
  - `generate_close_decision_signals(..., market_regime: Mapping[str, Any] | None = None)` & `select_public_track_orders(..., market_regime: Mapping[str, Any] | None = None)` & `evaluateUserSignals(...)`:
    - Blocks new buys when `market_regime["regime"] != "attack"` (`caution` or `bear`);
    - At `live_cycle_dd >= 0.08`, caps `effective_max_positions = 1` (in `public_track`: defensive single slot uses `slot_weight = 1.00`; in `screener.py` / `engine.js`: `remaining_slots = max(1 - held - pending_buys, 0)`, full cash allowed);
    - Emits live MA10 sell alert (`live_price < ma10` when `ma10 > 0` on `close_decision`) and stage-aware stop labels (`止损` / `保本离场` / `移动止盈`).
  - `settle_afterhours(..., market_regime: Mapping[str, Any] | None = None, sentiment_score: float | None = None)` & `settle_public_verification_track(..., market_regime: Mapping[str, Any] | None = None, sentiment_score: float | None = None)` & `settleLocalAccountDay(account, eodSettlement, options)`:
    - Migrates legacy positions lacking `peak_price`/`trailing_stage` and accounts lacking `all_time_peak_unit_nav`/`pause_trading_days`/`pause_events_count`/`resume_events_count`;
    - EOD exits use previous-day `stop_loss` with `classify_stop_exit`, plus MA10 close exit (`close < ma10` with limit-down rollover) and no fixed `+8%` cap when `take_profit <= 0`;
    - New buys initialize `peak_price = max(exec_price, close_p)` and `trailing_stage = "initial"`;
    - Surviving holdings update `peak_price = max(peak_price, high_p, close_p)` (new same-day close/midday buys keep `max(exec_price, close_p)`) and call `update_trailing_stop` for NEXT trading day;
    - EOD drawdown state machine: `cycle_dd > 0.15` → `buy_paused = True`, `pause_trading_days = 0`, `pause_events_count += 1`, log `RISK_PAUSE`; while paused, increment `pause_trading_days += 1` each settled trading day, and when `pause_trading_days >= 10` AND `regime == "attack"` AND `sentiment_score >= 50.0`, unlock (`buy_paused = False`, `pause_trading_days = 0`, reset cycle `peak_unit_nav = unit_nav`, preserve `all_time_peak_unit_nav`, `resume_events_count += 1`, log `RISK_RESUME`).
    - `apply_unlock_drawdown`, `unlock_public_track_drawdown`, `applyUnlockDrawdown` reset `pause_trading_days = 0` & cycle `peak_unit_nav` while preserving `all_time_peak_unit_nav`.

- [ ] **Step 1: Write failing tests in `tests/test_paper_account.py`, `tests/test_engine.py`, `tests/test_js_parity.py`**
  Cover: legacy position migration (`peak_price` missing); `caution`/`bear` blocking buys in live `close_decision`, `public_track`, and `evaluateUserSignals`; `8%` defensive 1-slot (`slot_weight = 1.00` on `public_track`, full cash on `localAccount`); causal EOD trailing stop ratchet + next-day `breakeven_exit` / `trailing_profit` + MA10 close exit (and limit-down rollover); 15% `RISK_PAUSE` (day 0) → blocked during `caution` or `sentiment < 50` → auto `RISK_RESUME` at day 10 (`attack` + `sentiment >= 50`) resetting cycle peak while preserving `all_time_peak_unit_nav`; JS `settleLocalAccountDay` & `evaluateUserSignals` parity.
- [ ] **Step 2: Run tests to verify RED**
  Run: `python -m pytest tests/test_paper_account.py tests/test_engine.py tests/test_js_parity.py -k "cooldown or trailing or ma10 or regime or migration or defensive" -v`
  Expected: FAIL.
- [ ] **Step 3: Implement updates in `src/ashare/engine/screener.py`, `src/ashare/account/paper.py`, and `site/js/engine.js`**
- [ ] **Step 4: Run tests to verify GREEN**
  Run: `python -m pytest tests/test_paper_account.py tests/test_engine.py tests/test_js_parity.py -v`
  Expected: PASS.
- [ ] **Step 5: Commit**
  Commit `src/ashare/engine/screener.py`, `src/ashare/account/paper.py`, `site/js/engine.js`, `tests/test_paper_account.py`, `tests/test_engine.py`, `tests/test_js_parity.py`.

---

### Task 4: Live Slot Pipeline, Zero-Timeout 60-Day MA10, Site Builder & Reporting

**Files:**
- Modify: `scripts/run_slot.py`
- Modify: `src/ashare/site_builder.py`
- Modify: `src/ashare/engine/reporting.py`
- Test: `tests/test_run_slot.py`, `tests/test_site_builder.py`

**Interfaces:**
- Consumes: Task 2 `compute_market_regime`; Task 3 updated `select_public_track_orders`, `settle_public_verification_track`.
- Produces:
  - `_compute_live_market_regime(indices, *, target_date, strategy_cfg, degraded_notes) -> dict[str, Any]` in `scripts/run_slot.py`: fetches `fetch_daily_kline(secid, limit=35, fqt=0, is_index=True)` for the 4 regime indices; `< 3` valid raises `ValueError` (Fatal `[异常]`, exit `2`); `3/4` records degraded warning.
  - `_load_prior_eod_close_series(site_data_dir, target_date, *, max_days=20) -> dict[str, list[dict[str, Any]]]` & `_compute_local_ma10(prior_series, current_close, *, current_ex_factor=1.0) -> float` in `scripts/run_slot.py`: computes `ma10` for `extra_tracked` from local `site/data/history/*.json` (adjusting prior closes across recorded `corporate_actions` `ex_factor`), 0 extra HTTP requests during `11:35`/`14:30`; `public_track` holdings fetch exact `fetch_daily_kline(code, limit=15, fqt=1)` (Fatal on error); Stage-2 `candidates[:15]` reuse computed `ma10`; `20:30 afterhours` does bounded degradable backfill (max 20 codes) for cold-start symbols.
  - `latest.json` & `today_feed.json` include `"market_regime"` and `decision_gates.market_regime`; `eod_settlement` includes `"market_regime"`, `"sentiment_score"`, and per-code `"ma10"`; `tracked_quotes.json` includes per-code `"ma10"`; `public_track.json` exposes `all_time_peak_unit_nav`, `global_drawdown_pct`, `pause_trading_days`, `pause_events_count`, `resume_events_count`, and per-position `peak_price`, `trailing_stage`.

- [ ] **Step 1: Write failing tests in `tests/test_run_slot.py` and `tests/test_site_builder.py`**
  Cover: 4-index regime computation (`4/4`, `3/4` degraded, `2/4` Fatal exit code `2`); zero-timeout local `ma10` calculation with ex-dividend adjustment; `public_track` holding `ma10` fetch failure raising Fatal; `eod_settlement` carrying `market_regime`, `sentiment_score`, and `ma10`; `public_track.json` exposing `global_drawdown_pct`, `pause_trading_days`, `peak_price`, `trailing_stage`; `reporting.py` zero AI clichés & trailing protection copy.
- [ ] **Step 2: Run tests to verify RED**
  Run: `python -m pytest tests/test_run_slot.py tests/test_site_builder.py -v`
  Expected: FAIL on new assertions.
- [ ] **Step 3: Implement updates in `scripts/run_slot.py`, `src/ashare/site_builder.py`, and `src/ashare/engine/reporting.py`**
- [ ] **Step 4: Run tests to verify GREEN**
  Run: `python -m pytest tests/test_run_slot.py tests/test_site_builder.py -v`
  Expected: PASS.
- [ ] **Step 5: Commit**
  Commit `scripts/run_slot.py`, `src/ashare/site_builder.py`, `src/ashare/engine/reporting.py`, `tests/test_run_slot.py`, `tests/test_site_builder.py`.

---

### Task 5: Backtest Pack Extractor, MA10-Survival Shards, Python/JS Backtest Kernels & Rebuild 13 Shards

**Files:**
- Modify: `src/ashare/backtest/engine.py`
- Modify: `src/ashare/backtest/pack.py`
- Modify: `scripts/build_backtest_pack.py`
- Modify: `site/js/backtest.js`
- Regenerate: `site/data/backtest/*.json`
- Test: `tests/test_backtest.py`, `tests/test_js_parity.py`

**Interfaces:**
- Consumes: Task 2 pure helpers (`compute_market_regime`, `resolve_effective_max_positions`, `calc_single_order_size`, `calc_trade_levels`, `update_trailing_stop`, `classify_stop_exit`, `compute_corporate_action_adjustment`).
- Produces:
  - Unified pack & monthly shards add `"market_regime": list[int]` (`2|1|0`), set default `max_hold_trading_days = 0`, and emit `strategy` trailing parameters.
  - `split_pack_into_monthly_shards` uses MA10-survival reachability for `carry_over: [[code, open_t1_day0_flag]]` when `max_hold == 0` (preserving `max_hold > 0` backward compatibility).
  - `run_pack_backtest_simulation(..., drawdown_mode: str = "cooldown")` ↔ `runBacktestFromPack(pack, { ..., drawdownMode = "cooldown" })`:
    - Supports `drawdown_mode` in `("cooldown", "lock", "off")`;
    - Fallback regime from `pack.benchmarks` if `pack.market_regime` absent;
    - Strict causal Phase A4 (`open_t1` uses queued `order["regime"]` + 09:30 `cur_eq_open` `live_cycle_dd`) & Phase B2 (`market_regime[day_idx]` + post-exit `cur_eq` `live_cycle_dd`);
    - Strict causal EOD trailing stop ratchet (`peak_price` initialized to `max(exec_price, close_p)` for `close_t`, updated `max(peak_price, high_p, close_p)` at EOD for `open_t1` / held positions, scaled by `ex_factor` on dividends);
    - Stage-aware sell `trigger_source` + MA10 close exit;
    - EOD `RISK_PAUSE` / `RISK_RESUME` audit rows; `max_drawdown_pct` computed from immutable `all_time_peak_unit_nav`;
    - Summary adds `drawdown_mode`, `pause_events_count`, `resume_events_count`, `currently_buy_paused`, `triggered_drawdown_pause` (`pause_events_count > 0`).

- [ ] **Step 1: Write failing tests in `tests/test_backtest.py` and `tests/test_js_parity.py`**
  Cover: `extract_backtest_pack` precomputing exact `market_regime` with warmup; MA10-survival `carry_over` carrying a 25-day winner across 2 month boundaries without missing bars; `close_t` not leaking pre-buy `high` into `peak_price`; `open_t1` using Day `T` regime and Day `T+1` open `live_cycle_dd`; trailing stop `+6%`/`+10%`/`+20%` & dividend `peak_price` scaling; `drawdown_mode` `"cooldown"` vs `"lock"` vs `"off"` + immutable global `max_drawdown_pct`; Python ↔ Node.js bit-for-bit parity across all 3 modes & both entry modes.
- [ ] **Step 2: Run tests to verify RED**
  Run: `python -m pytest tests/test_backtest.py tests/test_js_parity.py -k "regime or trailing or cooldown or carry_over or drawdown_mode" -v`
  Expected: FAIL.
- [ ] **Step 3: Implement updates in `src/ashare/backtest/engine.py`, `src/ashare/backtest/pack.py`, `scripts/build_backtest_pack.py`, and `site/js/backtest.js`**
- [ ] **Step 4: Run unit & parity tests to verify GREEN**
  Run: `python -m pytest tests/test_backtest.py tests/test_js_parity.py -v`
  Expected: PASS.
- [ ] **Step 5: Rebuild all 13 monthly shards in `site/data/backtest/` and run real-data Python ↔ Node.js parity across `6400`/`18888`/`100000` × `close_t`/`open_t1` × `cooldown`/`lock`/`off`**
  Run: `python scripts/build_backtest_pack.py --start 2025-12-26 --end 2026-12-25 --skip-sohu-check`
  Expected: exit 0, zero missing bars, and Python ↔ Node.js parity passes with zero diffs across all 18 combinations.
- [ ] **Step 6: Commit**
  Commit `src/ashare/backtest/engine.py`, `src/ashare/backtest/pack.py`, `scripts/build_backtest_pack.py`, `site/js/backtest.js`, `site/data/backtest/`, `tests/test_backtest.py`, `tests/test_js_parity.py`.

---

### Task 6: Mobile PWA UI, Expandable `参数设置` Pill, Live Views & SW Cache Bump

**Files:**
- Modify: `site/css/app.css`
- Modify: `site/js/backtest_view.js`
- Modify: `site/js/app.js`
- Modify: `site/sw.js`
- Test: `tests/test_site_frontend.py`

**Interfaces:**
- Consumes: Task 3 `evaluateUserSignals`/`settleLocalAccountDay` new fields; Task 5 `runBacktestFromPack` `drawdownMode` & `RISK_PAUSE`/`RISK_RESUME` trades.
- Produces:
  - `site/js/backtest_view.js` & `site/css/app.css`:
    - `<details class="bt-advanced" id="backtest-advanced"><summary class="bt-adv-summary">`: left column (`参数设置` + summary string), right pill (`<span class="bt-adv-pill bt-adv-pill-open">调参数 ▾</span><span class="bt-adv-pill bt-adv-pill-close">收起 ▴</span>`) toggled purely via CSS `details[open]`;
    - New `<select id="backtest-drawdown-select" name="drawdownMode">` with options `冷静期重启` / `严格锁死` / `关闭熔断` (zero parentheses);
    - Trade badges for `买入`, `卖出`, `保本`, `移动止盈`, `除权`, `熔断`, `重启`; pause/resume summary banner.
  - `site/js/app.js`:
    - Wire `drawdownMode` in `backtestForm`, `change` listener, `runLocalBacktest`, and `pruneEvictedBacktestCache` (`"ashare-backtest-pack-v2"`);
    - Update `今日` tab (4-index trend regime badge + trailing protection rule instead of fixed `+8%` take-profit);
    - Update `账本` tab (protection stage badge `初始止损`/`已保本`/`移动止盈`/`高位锁利`, updated trailing stop price, `最高价`, 8% single-slot defense note, 15% cooldown `已冷静 X/10 交易日` banner);
    - Update `验证` tab (public track global drawdown, trend regime, protection stages, cooldown countdown, updated rules summary).
  - `site/sw.js`: `SHELL_CACHE = "ashare-pwa-shell-v7"`, `BACKTEST_CACHE = "ashare-backtest-pack-v2"`.

- [ ] **Step 1: Write failing frontend contract tests in `tests/test_site_frontend.py`**
  Cover: `调参数 ▾` / `收起 ▴` CSS-toggled summary pill; `backtest-drawdown-select` with `冷静期重启`/`严格锁死`/`关闭熔断` and zero parentheses on all labels/options; `RISK_PAUSE`/`RISK_RESUME`/`保本`/`移动止盈` trade badges rendered by `renderBacktestSubTab`; SW cache version `v7` / `v2` synced with `app.js`; `node --check` clean syntax across all 7 JS files.
- [ ] **Step 2: Run tests to verify RED**
  Run: `python -m pytest tests/test_site_frontend.py -v`
  Expected: FAIL on new frontend assertions.
- [ ] **Step 3: Implement updates in `site/css/app.css`, `site/js/backtest_view.js`, `site/js/app.js`, and `site/sw.js`**
- [ ] **Step 4: Run tests + JS syntax check to verify GREEN**
  Run: `python -m pytest tests/test_site_frontend.py -v` and `node --check` on all 7 `site/js/*.js` + `site/sw.js`.
  Expected: PASS, 0 syntax errors.
- [ ] **Step 5: Commit**
  Commit `site/css/app.css`, `site/js/backtest_view.js`, `site/js/app.js`, `site/sw.js`, `tests/test_site_frontend.py`.

---

### Closing Verification

- [ ] Run full test suite: `python -m pytest -v` → Expected: 100% PASS, 0 skipped/failed.
- [ ] Run real-data Python ↔ Node.js parity check across `6400`/`18888`/`100000` × `close_t`/`open_t1` × `cooldown`/`lock`/`off` → Expected: 18/18 exact match.
- [ ] Dispatch fresh whole-branch senior code reviewer (per `executing-plans` + `requesting-code-review`), resolve any Critical/Important findings with RED→GREEN tests in one pass.
- [ ] Merge cleanly into `main`, `git pull --rebase origin main && git push`, verify GitHub Actions Pages deploy succeeds, and run live 375×812 mobile browser QA on `https://lovins051120-hub.github.io/ashare-cloud-assistant/`.
