# A 股开源看盘选股助手（手机 PWA 版）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Convert the private single-user QQ Mail A-share assistant into a zero-server-cost, MIT-licensed public open-source mobile PWA hosted on GitHub Pages, where GitHub Actions publishes capital-agnostic public market/candidate JSONs and each user enters their own capital and broker settings locally on their phone.

**Architecture:** The existing Python market/board/risk/sentiment engine runs capital-agnostically in GitHub Actions across 6 Beijing-time slots, projecting compact public JSON feeds (`site/data/*.json`) plus a standardized `1.0000` unit-NAV public verification ledger (`data/public_track/`). A zero-build Vanilla HTML/CSS/ES-Module PWA (`site/`) deployed via GitHub Pages consumes those feeds, applies exact Python-parity fee/rounding/lot-sizing/EOD-replay rules locally in `localStorage`, and surfaces `[异常]` cards on fatal data failures instead of stale data.

**Tech Stack:** Python 3.12+ (`requests`, `pytest`, stdlib), GitHub Actions + GitHub Pages (`actions/upload-pages-artifact@v3`, `actions/deploy-pages@v4`), Vanilla HTML5 + CSS3 + ES2022 Modules (`site/js/*.js`), native SVG charts, Node.js (dev/CI parity testing only; zero npm packages).

**Spec:** `docs/superpowers/specs/2026-12-25-open-source-mobile-pwa-design.md`

## Global Constraints

- **Zero hardcoded personal capital** (`6400` must not exist anywhere in code, config, workflows, or frontend).
- **Zero QQ Mail & single-user server secrets** (`MAIL_FROM`, `MAIL_CODE`, `MAIL_TO`, `INITIAL_CAPITAL`, `mailer.py`, `sync_account.yml` completely removed).
- **Main Board only**: `60`/`00` prefix; exclude `30`/`68`/`8`/`4`/`92`, ST, `< 60` trading days listed, suspended, 5d avg turnover `< 1e8`, turnover rate `< 1.5%`, 30d risk announcements (whitelist preserved), 30d unlock `FREE_RATIO >= 0.02`, latest `REPORT_DATE` pre-loss.
- **3–5 target picks & ETF isolation**: afford-filter Top 15 then cap to Top 5 (`pick_count_max = 5`), never pad when `< 3` qualify; STAR ETFs (`588000`, `588170`, `588200`, `588800`) strictly in independent reference panel.
- **Strict freshness & transparency**: fatal data/freshness/calendar failures MUST write a timestamped `[异常]` card (`latest_status: "error"`) with ZERO buy/sell recommendations, preserve prior history, and exit with code `2` (after deploying the error card to Pages).
- **Verification dual gate & 15% drawdown pause**: `【未验证】` tag shown until BOTH `>= 180` natural days AND `>= 120` valid trading snapshots; `> 15%` unit-NAV drawdown pauses buys until manual review unlock.
- **Zero external CDNs & zero Node build step**: `site/` uses self-contained vanilla JS/CSS + native SVG so mainland mobile browsers load cleanly without VPN.
- **Plain A-share vernacular & red-up/green-down (`红涨绿跌`)**: banned AI clichés (`综上所述`, `值得注意的是`, `总体来看`, `赋能`, `生态闭环`, `总而言之`, `不难发现`, `从宏观层面来看`) forbidden across backend summaries and UI copy.
- **Size budgets**: `manifest.json < 3 KB`, `latest.json < 50 KB`, `today_feed.json < 80 KB`, `public_track.json < 40 KB`, `tracked_quotes.json < 15 KB`, `history/YYYY-MM-DD.json < 45 KB` (rolling 60 trading days).
- **Calendar & offline backtester preserved**: `data/calendar.json` (through `2027-12-31`, 30-day renewal warning) and `src/ashare/backtest/engine.py` + `scripts/run_backtest.py` remain intact and passing.

## Review Focus

1. **Corrupted `localStorage` or malformed JSON backup import** — `site/js/storage.js` must reject invalid imports without overwriting existing user holdings/cash and safely default missing schema fields (pinned in Task 5 `tests/test_js_parity.py`).
2. **"免 5" (`commission_min = 0`) minimum economic amount boundary** — when `commission_min == 0` and proportional roundtrip rate is already `<= max_roundtrip_fee_pct`, `calcMinEconomicAmount` must return `1` cleanly instead of looping or failing (pinned in Task 5 `tests/test_js_parity.py`).
3. **Day-0 / 0–1 data point public track & chart rendering** — before the first trading snapshot accumulates, `site_builder.py`, `charts.js`, and `app.js` must render `0 / 180 天` and empty/single-point SVG charts cleanly without `NaN` or division by zero (pinned in Task 3 `tests/test_site_builder.py` and Task 6 `tests/test_site_frontend.py`).
4. **Multi-day offline replay encountering an `[异常]` gap day** — if Day `T+2` failed (`eod_settlement: null`) between valid Days `T+1` and `T+3`, `replayMissedEodDays` must skip `T+2` without crashing or marking holdings untracked, and settle `T+1` then `T+3` in chronological order (pinned in Task 5 `tests/test_js_parity.py`).
5. **Invalid user capital inputs (`""`, `"0"`, `"-100"`, `"NaN"`, `"abc"`, `Infinity`)** — `site/js/engine.js` and the mobile capital bar must reject invalid values cleanly without emitting `NaN` shares or corrupting cash (pinned in Task 5 `tests/test_js_parity.py`).

---

## File Structure Overview

- **Delete:** `src/ashare/mailer.py`, `scripts/test_mail.py`, `scripts/sync_account.py`, `scripts/run_phase0_gate.py`, `.github/workflows/sync_account.yml`, `.github/workflows/phase0_gate.yml`
- **Create:**
  - `LICENSE` (MIT License)
  - `src/ashare/site_builder.py` (public JSON generator, `[异常]` card writer, 60-day history archiver, 15-day tracked symbol collector)
  - `site/index.html`, `site/manifest.webmanifest`, `site/sw.js`, `site/icons/icon.svg`
  - `site/css/app.css` (bright finance + dark toggle, `红涨绿跌`, 4-tab mobile layout)
  - `site/js/engine.js` (Python-parity rounding, fees, lot sizing, affordability-first Top 5, local ledger & multi-day EOD replay)
  - `site/js/storage.js` (versioned `localStorage` + safe JSON backup export/import)
  - `site/js/charts.js` (zero-dependency SVG NAV vs 5-benchmark chart)
  - `site/js/app.js` (4-tab mobile UI controller, sticky capital bar, settings modal, 90s auto-poll, unread dot, post-cutoff manual entry modal)
  - `tests/test_site_builder.py`, `tests/test_js_parity.py`, `tests/test_site_frontend.py`
- **Modify:**
  - `config/account.json`, `config/settings.json`, `src/ashare/config.py`
  - `src/ashare/engine/screener.py`, `src/ashare/account/paper.py`, `src/ashare/engine/reporting.py`
  - `scripts/run_slot.py`, `.github/workflows/ashare_schedule.yml`
  - `tests/test_phase0.py`, `tests/test_engine.py`, `tests/test_paper_account.py`, `tests/test_run_slot.py`
  - `AGENTS.md`, `README.md`

---

### Task 1: Open-Source Cleanup, MIT License, and Removal of QQ Mail / Single-User Server Sync

**Files:**
- Delete: `src/ashare/mailer.py`, `scripts/test_mail.py`, `scripts/sync_account.py`, `scripts/run_phase0_gate.py`, `.github/workflows/sync_account.yml`, `.github/workflows/phase0_gate.yml`
- Create: `LICENSE`
- Modify: `config/account.json`, `config/settings.json`, `src/ashare/config.py`, `tests/test_phase0.py`, `tests/test_paper_account.py`

**Interfaces:**
- Produces:
  - `config/account.json` (keys: `max_positions`, `lot_size`, `fees`, `rules`, `risk` — no `initial_capital`)
  - `config/settings.json` (removes `mail`; adds `site: {"history_keep_days": 60, "tracked_quotes_lookback_days": 15, "public_track_max_positions": 2, "public_track_slot_weight": 0.50}`)
  - `ashare.config.SITE_DIR: Path` (`REPO_ROOT / "site"`) and `ashare.config.SITE_DATA_DIR: Path` (`SITE_DIR / "data"`)
  - `ashare.config.validate_account_config(cfg: Mapping[str, Any]) -> dict[str, Any]` (succeeds with no `initial_capital` key; still validates fee invariants)

- [ ] **Step 1: Update `tests/test_phase0.py` and `tests/test_paper_account.py` for mail/sync removal and new `site` config**

Replace mail & `run_phase0_gate` tests in `tests/test_phase0.py` with assertions checking: `"initial_capital" not in account`, `"mail" not in settings`, `settings["site"]["history_keep_days"] == 60`, `tracked_quotes_lookback_days == 15`, `public_track_max_positions == 2`, `public_track_slot_weight == 0.5`, `(REPO_ROOT / "LICENSE").exists()`, `mailer.py` & `sync_account.yml` absent, plus keep `probe_sources` & `validate_account_config` tests. In `tests/test_paper_account.py`, remove only the `sync_account.py` CLI invocation while keeping all direct `paper.py` function assertions.

- [ ] **Step 2: Run targeted tests to verify they fail before cleanup**

Run: `python -m pytest tests/test_phase0.py -v`
Expected: FAIL (`initial_capital` still in `account`, `mail` still in `settings`, `LICENSE` missing, `mailer.py` exists).

- [ ] **Step 3: Remove legacy mail/sync files, add `LICENSE`, and update configs & `src/ashare/config.py`**

- Delete `src/ashare/mailer.py`, `scripts/test_mail.py`, `scripts/sync_account.py`, `scripts/run_phase0_gate.py`, `.github/workflows/sync_account.yml`, `.github/workflows/phase0_gate.yml`.
- Create standard MIT `LICENSE` (2026, `lovins051120-hub`).
- Update `config/account.json` to remove `"initial_capital": null`.
- Update `config/settings.json` to remove `"mail"` and add `"site": {"history_keep_days": 60, "tracked_quotes_lookback_days": 15, "public_track_max_positions": 2, "public_track_slot_weight": 0.50}`.
- Update `src/ashare/config.py`: export `SITE_DIR = REPO_ROOT / "site"` and `SITE_DATA_DIR = SITE_DIR / "data"`, and update `resolve_initial_capital` error text for offline backtest CLI.

- [ ] **Step 4: Run tests to verify Task 1 passes**

Run: `python -m pytest tests/test_phase0.py tests/test_paper_account.py tests/test_backtest.py -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 1**

```bash
git add -A
git commit -m "chore(oss): add MIT license, remove QQ mail and single-user server sync"
```

---

### Task 2: Capital-Agnostic Screener (`Top 15` Public Pool) & Public Strategy Verification Track (`1.0000` Unit-NAV)

**Files:**
- Modify: `src/ashare/engine/screener.py`, `src/ashare/account/paper.py`
- Test: `tests/test_engine.py`, `tests/test_paper_account.py`

**Interfaces:**
- Consumes: `ashare.config.load_account_config`, `ashare.config.load_settings`, `ashare.sources.market.calc_limit_prices`, `ashare.sources.market.round_half_up`
- Produces:
  - `stage1_filter_candidates(..., total_equity: float | None = None, ...)` — when `total_equity is None`, skips the 1-lot affordability filter so high-price compliant Main Board stocks remain in the public pool.
  - `prepare_public_candidates(*, scored_candidates: list[dict[str, Any]], strategy_cfg: Mapping[str, Any], target_trade_date: str, limit: int = 15) -> list[dict[str, Any]]` — returns up to Top 15 scored candidates enriched with `limit_down`, `limit_up`, `headroom_to_limit`, `max_buy_price`, `stop_loss`, `take_profit`, `abandon_rule`, `reason`, `qualifies_public_rules: bool`, and `rule_block_reasons: list[str]`.
  - `DEFAULT_PUBLIC_TRACK_DIR = DATA_DIR / "public_track"`
  - `init_public_track_state(*, as_of_date: str) -> dict[str, Any]` — `unit_nav=1.0`, `cash_weight=1.0`, `peak_unit_nav=1.0`, `current_drawdown_pct=0.0`, `buy_paused=False`, `benchmark_base_closes={}`, `positions=[]`, `pending_orders=[]` (zero RMB capital).
  - `load_or_init_public_track(track_dir: Path = DEFAULT_PUBLIC_TRACK_DIR, *, as_of_date: str) -> tuple[dict[str, Any], bool]`
  - `select_public_track_orders(*, state: Mapping[str, Any], target_trade_date: str, now_time_bj: str, sentiment: Mapping[str, Any], public_candidates: list[dict[str, Any]], board_lookup: Mapping[str, Mapping[str, Any]], live_position_quotes: Mapping[str, Mapping[str, Any]], account_cfg: Mapping[str, Any], settings_cfg: Mapping[str, Any], force: bool = False) -> dict[str, Any]` — caps strictly to `Top 5` (`pick_count_max = 5`), max `2` positions, max `1` per `board_code`, equal `0.50` target slot weight, respects `14:45` BUY / `14:54` SELL cutoffs and `>15%` live drawdown pause.
  - `settle_public_verification_track(state: dict[str, Any], *, target_trade_date: str, daily_bars_by_code: Mapping[str, Mapping[str, Any] | None], zt_codes: Iterable[str], benchmark_closes: Mapping[str, float], benchmark_prev_closes: Mapping[str, float] | None, account_cfg: Mapping[str, Any], settings_cfg: Mapping[str, Any], dividend_fetcher: Callable | None = None, track_dir: Path | None = None, force: bool = False) -> dict[str, Any]` — settles proportional-weight holdings (`buy_fee_rate = r_c + r_t`, `sell_fee_rate = r_c + r_t + r_s`, `slip = 0.0010`, zero min-5 distortion), handles T+1, ex-dividend/split via `weight_shares`, suspension, limit-down rollover, 15% pause, and computes all 5 benchmark NAVs & excess returns (`benchmarks: dict[str, dict[str, float]]`).
  - `unlock_public_track_drawdown(state: dict[str, Any], *, reason: str, as_of_date: str, track_dir: Path | None = None) -> dict[str, Any]`

- [ ] **Step 1: Write failing tests in `tests/test_engine.py` and `tests/test_paper_account.py`**

Add:
- `test_stage1_capital_agnostic_and_prepare_public_candidates_top15`: asserts a 1500 RMB stock passes `stage1_filter_candidates(total_equity=None)` and `prepare_public_candidates` returns Top 15 with valid `stop_loss < ref_price`, `take_profit`, `max_buy_price`, `abandon_rule`, `reason`, `qualifies_public_rules`.
- `test_public_verification_track_unit_nav_5_benchmarks_and_unlock`: asserts `init_public_track_state` has no RMB `initial_capital`, `select_public_track_orders` caps strictly to Top 5 of 15 candidates with `slot_weight == 0.50`, `settle_public_verification_track` applies proportional buy/sell fees + slippage + T+1 + corporate action continuity + suspension + limit-down rollover + all 5 benchmark NAVs/excess returns + `>15%` drawdown pause, and `unlock_public_track_drawdown` clears pause and logs `SYNC_AUDIT`.

- [ ] **Step 2: Run tests to verify failure**

Run: `python -m pytest tests/test_engine.py::test_stage1_capital_agnostic_and_prepare_public_candidates_top15 tests/test_paper_account.py::test_public_verification_track_unit_nav_5_benchmarks_and_unlock -v`
Expected: FAIL.

- [ ] **Step 3: Implement capital-agnostic screener and public verification track**

In `src/ashare/engine/screener.py`, update `stage1_filter_candidates` (`total_equity: float | None = None`) and add `prepare_public_candidates`. In `src/ashare/account/paper.py`, add `init_public_track_state`, `load_or_init_public_track`, `set_public_pending_orders`, `select_public_track_orders`, `settle_public_verification_track`, `unlock_public_track_drawdown`, plus persistence helpers (`load_public_track_nav`, `load_public_track_trades`). Use `weight_shares = alloc_weight / (exec_price * (1 + buy_fee_rate))` so `unit_nav = cash_weight + sum(weight_shares * px)` maintains exact share-equivalent continuity across corporate actions and price moves with zero RMB assumption.

- [ ] **Step 4: Run tests to verify Task 2 passes**

Run: `python -m pytest tests/test_engine.py tests/test_paper_account.py -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 2**

```bash
git add src/ashare/engine/screener.py src/ashare/account/paper.py tests/test_engine.py tests/test_paper_account.py
git commit -m "feat(engine): add capital-agnostic Top 15 screener and 1.0000 public verification track"
```

---

### Task 3: Public Site Data Builder (`src/ashare/site_builder.py`)

**Files:**
- Create: `src/ashare/site_builder.py`
- Modify: `src/ashare/engine/reporting.py`
- Test: `tests/test_site_builder.py`

**Interfaces:**
- Consumes: `ashare.engine.reporting.assert_no_ai_cliches`, `ashare.config.SITE_DATA_DIR`, `ashare.calendar.TradingCalendar`
- Produces:
  - `build_slot_summary_card(slot: str, payload: Mapping[str, Any]) -> dict[str, str]` in `reporting.py` — returns `{"title", "headline", "subline"}` in plain trader vernacular and enforces `assert_no_ai_cliches`.
  - `collect_tracked_codes(snapshots_dir: Path, public_track_state: Mapping[str, Any], *, target_date: str, cal: TradingCalendar, lookback_trading_days: int = 15) -> list[str]`
  - `publish_slot_success(*, site_data_dir: Path, snapshots_dir: Path, slot: str, target_trade_date: str, run_time_bj: str, slot_payload: Mapping[str, Any], public_track_state: Mapping[str, Any], public_track_nav_rows: list[dict[str, Any]], public_track_trades: list[dict[str, Any]], tracked_quotes: Mapping[str, Any] | None, eod_settlement: Mapping[str, Any] | None, verification_status: Mapping[str, Any], calendar_renewal_warning: str, settings_cfg: Mapping[str, Any]) -> dict[str, Path]`
  - `publish_slot_error(*, site_data_dir: Path, snapshots_dir: Path, slot: str, slot_label: str, target_trade_date: str, run_time_bj: str, reason: str, details: str, verification_status: Mapping[str, Any], calendar_renewal_warning: str, settings_cfg: Mapping[str, Any]) -> dict[str, Path]`
  - `publish_public_track_only(*, site_data_dir: Path, public_track_state: Mapping[str, Any], public_track_nav_rows: list[dict[str, Any]], public_track_trades: list[dict[str, Any]], settings_cfg: Mapping[str, Any]) -> Path`

- [ ] **Step 1: Write failing tests in `tests/test_site_builder.py`**

Tests covering:
1. `test_publish_slot_success_builds_all_public_json_within_size_budgets`: verifies all 6 JSON files (`manifest.json < 3 KB`, `latest.json < 50 KB`, `today_feed.json < 80 KB`, `public_track.json < 40 KB`, `tracked_quotes.json < 15 KB`, `history/2026-12-25.json < 45 KB`), exact `eod_settlement` fields (`quotes_by_code`, `zt_codes`, `boards_by_code`, `benchmark_closes`, `benchmark_prev_closes`), and Day-0 empty `nav_history` (Review Focus #3).
2. `test_publish_slot_error_sets_active_alert_without_overwriting_history`: after a normal `midday` publish, an `afterhours` error writes `manifest.latest_status == "error"`, `active_alert` populated, `latest.json.status == "error"` with empty `candidates`/signals, prepends `[异常]` card to `today_feed.json` while keeping prior `midday` card and `history/*.json` untouched.
3. `test_history_prunes_beyond_60_days_and_collect_tracked_codes_15_day_window`: verifies 65 history files prune down to latest 60, and `collect_tracked_codes` unions active holdings + last 15 trading days' snapshot candidates only.

- [ ] **Step 2: Run test to verify failure**

Run: `python -m pytest tests/test_site_builder.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `build_slot_summary_card` in `src/ashare/engine/reporting.py` and `src/ashare/site_builder.py`**

Make sure `publish_slot_success` resets `active_alert = None` and `latest_status = "ok"` on recovery, while `publish_slot_error` sets `latest_status = "error"`, keeps `today_feed.json` deduplicated by `(target_trade_date, slot)` ordered newest-first, and preserves `public_track.json`/`tracked_quotes.json`.

- [ ] **Step 4: Run tests to verify Task 3 passes**

Run: `python -m pytest tests/test_site_builder.py tests/test_engine.py -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 3**

```bash
git add src/ashare/site_builder.py src/ashare/engine/reporting.py tests/test_site_builder.py
git commit -m "feat(site): add public JSON builder, error-card publisher, and 60-day history archiver"
```

---

### Task 4: Capital-Agnostic `scripts/run_slot.py` & GitHub Pages Workflow

**Files:**
- Modify: `scripts/run_slot.py`, `.github/workflows/ashare_schedule.yml`, `tests/test_run_slot.py`

**Interfaces:**
- Consumes: `prepare_public_candidates`, `load_or_init_public_track`, `select_public_track_orders`, `settle_public_verification_track`, `unlock_public_track_drawdown`, `site_builder.*`
- Produces:
  - `scripts/run_slot.py`: `--slot`, `--date`, `--dry-run`, `--git-push`, `--force`, `--data-dir`, `--site-data-dir`, `--unlock-public-track`, `--unlock-reason`. Exit codes: `0` (OK/skip), `2` (fatal data error after writing & pushing `[异常]` card), `3` (git push failed after 3 retries).
  - `.github/workflows/ashare_schedule.yml`: 6 UTC crons + `workflow_dispatch` + `push` on `site/**`; `permissions: {contents: write, pages: write, id-token: write}`; deploys `site/` via `actions/upload-pages-artifact@v3` + `actions/deploy-pages@v4` on both exit `0` and exit `2` (so `[异常]` banner goes live!) then exits with `$SLOT_EXIT`.

- [ ] **Step 1: Rewrite `tests/test_run_slot.py` for zero-mail capital-agnostic public publishing**

Tests covering:
1. All 6 slots run end-to-end with zero capital & zero mail env vars, producing valid `site/data/*.json` (Top 15 candidates at `close_decision`, `eod_settlement` + `public_track` settlement at `afterhours`, `midday` never writes `hot_history.csv` or `pending_orders`).
2. Non-trading day silent skip (`exit_code == 0`, `site/data/` untouched), disabled slot skip, snapshot idempotency skip & `--force` override.
3. `auction` wait window / `forbid_before_bj` / delayed label; `close_decision` post-fetch `14:45` second deadline check.
4. Fatal stale-data / calendar-expired error publishes `[异常]` card to `site/data/manifest.json` & `today_feed.json`, commits/pushes `site/data/` when `git_push=True`, and exits `2`.
5. Git push commits both `data/` and `site/data/`, retries 3x with `git rebase --abort`, exits `3` on failure.
6. `--unlock-public-track --unlock-reason "复盘完成"` unlocks paused `public_track`, updates `site/data/public_track.json`, exits `0`.
7. `.github/workflows/ashare_schedule.yml` contract: 6 crons, `github.event.schedule`, `pages: write`, `id-token: write`, `upload-pages-artifact`, `deploy-pages`, `push` on `site/**`, zero `MAIL_*`/`INITIAL_CAPITAL`/`6400`/`CRON_TZ`, and propagates `SLOT_EXIT` after Pages deploy.

- [ ] **Step 2: Run `tests/test_run_slot.py` to verify failure**

Run: `python -m pytest tests/test_run_slot.py -v`
Expected: FAIL.

- [ ] **Step 3: Refactor `scripts/run_slot.py` and `.github/workflows/ashare_schedule.yml`**

- Remove `mailer` and personal `paper_account` paths from `scripts/run_slot.py`.
- Wire `public_track`, rolling 15-day `tracked_quotes` (`close_decision`) & `eod_settlement` (`afterhours` with explicit suspension detection and per-code corporate-action dividend check when `abs(prev_close - last_close) > 0.005`), `site_builder.publish_slot_success` / `publish_slot_error`, `--unlock-public-track`, and multi-path `git add` for `data/` + `site/data/`.
- Update `.github/workflows/ashare_schedule.yml` with `pages` environment deployment and `SLOT_EXIT` propagation.

- [ ] **Step 4: Run full Python test suite**

Run: `python -m pytest -v`
Expected: PASS across all Python tests.

- [ ] **Step 5: Commit Task 4**

```bash
git add scripts/run_slot.py .github/workflows/ashare_schedule.yml tests/test_run_slot.py
git commit -m "feat(scheduler): make run_slot capital-agnostic and deploy public PWA via GitHub Pages"
```

---

### Task 5: Browser Deterministic Engine (`site/js/engine.js` & `site/js/storage.js`) + Python ↔ JS Parity Tests

**Files:**
- Create: `site/js/engine.js`, `site/js/storage.js`
- Test: `tests/test_js_parity.py`

**Interfaces:**
- Produces (`site/js/engine.js`):
  - `roundHalfUp(value, ndigits = 2)`
  - `calcBuyFee(gross, feesCfg)`, `calcSellFee(gross, feesCfg)`, `roundtripFeePct(gross, feesCfg)`, `calcMinEconomicAmount(feesCfg)`
  - `maxAffordableLots(bufferedPrice, budget, feesCfg, lotSize = 100)`
  - `calcSingleOrderSize(refPrice, { remainingCash, remainingSlots, totalEquity, accountCfg })`
  - `validateCapitalInput(raw) -> { ok, value, error }`
  - `evaluateUserSignals({ slot, latestData, trackedQuotes, localAccount, userSettings, accountDefaults })` — filters `candidates` (Top 15) by 1-lot affordability FIRST, caps affordable pool to **Top 5**, executes sequential greedy sizing for user's `availableCash`, `maxPositions` (1 or 2), `commissionRate`, `commissionMin` (`5` or `0`), checks local holdings for `14:30` sell alerts, computes `postCutoffMode` (`buy_cutoff_hit || slot === 'afterhours'`).
  - `settleLocalAccountDay(account, eodSettlement, { tradeDate, feesCfg, maxPositions, maxDrawdownPausePct })` — T+1 unlock, corporate actions, auto fixed stop-loss/take-profit + limit-down rollover, opt-in confirmed `pendingOrders`, explicit `trackingStatus: "manual_required"` when absent from `quotes_by_code` vs `"suspended"` when present with `suspended: true`, 15% drawdown pause, 5-benchmark NAVs.
  - `replayMissedEodDays(account, historyDays, options)` — replays settled dates `> account.lastSettledDate` chronologically, cleanly skipping `[异常]` days where `eod_settlement == null`.
  - `initLocalAccount`, `queuePendingOrder`, `applyManualBuy`, `applyManualSell`, `updateManualPositionPrice`, `applyDeposit`, `applyWithdraw`, `applyUnlockDrawdown`.
- Produces (`site/js/storage.js`):
  - `DEFAULT_USER_SETTINGS`, `loadUserSettings(storage)`, `saveUserSettings(storage, settings)`, `loadLocalAccount(storage)`, `saveLocalAccount(storage, account)`, `exportBackupJson(state)`, `parseAndValidateBackupJson(rawText)`, `getLastSeenUpdatedAt(storage)`, `setLastSeenUpdatedAt(storage, ts)`.

- [ ] **Step 1: Write failing parity & Review-Focus tests in `tests/test_js_parity.py`**

Tests invoke `node --input-type=module` importing `site/js/engine.js` & `site/js/storage.js` and assert exact match against Python across:
1. `roundHalfUp`, fees, `calcMinEconomicAmount`: default min-5 (`2875`) AND free-5 `commission_min=0` returning `1` cleanly (Review Focus #2).
2. Parameterized capitals `{2000, 5000, 10000, 50000, 100000}`: `calcSingleOrderSize` matches Python bit-for-bit; affordability-first Top 5 cap verified on a 15-candidate list.
3. Multi-day offline `replayMissedEodDays` across Day `T+1` (ex-dividend + auto stop-loss), Day `T+2` (`eod_settlement: null` error day — Review Focus #4), and Day `T+3` (confirmed BUY settlement + `untracked` holding marked `manual_required` vs `suspended` holding kept frozen).
4. `validateCapitalInput` rejects `""`, `"0"`, `"-100"`, `"NaN"`, `"abc"`, `Infinity` (Review Focus #5); `parseAndValidateBackupJson` rejects corrupted JSON without mutating existing `storage` state (Review Focus #1).

- [ ] **Step 2: Run `tests/test_js_parity.py` to verify failure**

Run: `python -m pytest tests/test_js_parity.py -v`
Expected: FAIL (`ERR_MODULE_NOT_FOUND`).

- [ ] **Step 3: Implement `site/js/engine.js` and `site/js/storage.js`**

Implement integer-scaled string-decimal `roundHalfUp` matching Python `Decimal(ROUND_HALF_UP)` and exact fee/lot/settlement semantics.

- [ ] **Step 4: Run syntax check and parity tests**

Run: `node --check site/js/engine.js; node --check site/js/storage.js; python -m pytest tests/test_js_parity.py -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 5**

```bash
git add site/js/engine.js site/js/storage.js tests/test_js_parity.py
git commit -m "feat(pwa): implement Python-parity browser engine, storage, and cross-language parity tests"
```

---

### Task 6: Mobile-First PWA Interface (`site/`) & Day-0 Bootstrap Data

**Files:**
- Create: `site/index.html`, `site/manifest.webmanifest`, `site/sw.js`, `site/icons/icon.svg`, `site/css/app.css`, `site/js/charts.js`, `site/js/app.js`
- Create: `site/data/manifest.json`, `site/data/latest.json`, `site/data/today_feed.json`, `site/data/public_track.json`, `site/data/tracked_quotes.json`
- Test: `tests/test_site_frontend.py`

**Interfaces:**
- Consumes: `site/js/engine.js`, `site/js/storage.js`, `site/data/*.json`
- Produces:
  - `site/js/charts.js`: `renderNavComparisonSvg(navHistory, benchmarkCode, benchmarkName, { darkMode }) -> string` (handles 0, 1, or N points cleanly with zero `NaN` — Review Focus #3).
  - Full zero-build mobile PWA under `site/` with relative URLs (`./data/...`, `./js/...`) compatible with GitHub Pages subpath deployment.

- [ ] **Step 1: Write failing tests in `tests/test_site_frontend.py`**

Tests asserting:
1. All required files exist; `manifest.webmanifest` and bootstrap `site/data/*.json` are valid JSON with Day-0 schema (`latest_status: "ok"`, `public_track.unit_nav == 1.0`).
2. Zero external CDN `<script>`/`<link>` tags in `site/index.html`, zero hardcoded `6400`, zero banned AI clichés across `site/`, compliance disclaimer present.
3. `site/js/charts.js` executed via Node renders valid `<svg` with zero `NaN` for `0` points, `1` point (Review Focus #3), and `25` points across all 5 benchmarks.
4. `node --check` passes on `site/js/charts.js`, `site/js/app.js`, and `site/sw.js`.

- [ ] **Step 2: Run `tests/test_site_frontend.py` to verify failure**

Run: `python -m pytest tests/test_site_frontend.py -v`
Expected: FAIL.

- [ ] **Step 3: Build `site/` PWA and Day-0 bootstrap `site/data/*.json`**

Implement:
- Bright finance aesthetic (`#F6F7F9` bg, `#FFFFFF` cards, `#E53935` red-up, `#00A854` green-down, `tabular-nums`, dark mode toggle `[data-theme="dark"]`).
- Persistent top header (title, latest update time, refresh pill, dark toggle, settings gear), conditional pinned red banner (`[异常]` error card or `>15%` personal drawdown pause), sticky capital input bar (`我的本金 [ 输入 ] [确认重算]`, collapses to summary chip once filled).
- 4 mobile bottom tabs (`今日` / `板块` / `账本` / `验证`):
  - `今日`: 6-slot switcher pills with unread dot, 90s foreground auto-poll, hero conclusion + sentiment gauge + `【未验证】`, personalized 6-element buy cards + 1-tap confirm (auto-switches to pre-filled `"补录实盘买入"` after `14:45` or `20:30`), personal 14:30 sell alerts, independent STAR ETF panel, Top 6 news.
  - `板块`: 4-stage badges + full Main Board watchlist with per-user missing reasons.
  - `账本`: local unitized NAV, drawdown bar + manual unlock form, 5-benchmark excess warning, automatic multi-day EOD catch-up banner, holdings with explicit `manual_required` vs `suspended` tags, manual buy/sell/update-price/deposit/withdraw/reset, JSON backup export/import, privacy note.
  - `验证`: native SVG chart vs 5 selectable benchmarks, `【未验证】` 180d/120d progress bars, 60-day historical date selector, read-only transparent rulebook, MIT & non-investment-advice disclaimer.
- Day-0 bootstrap `site/data/*.json` so first deploy opens cleanly immediately.

- [ ] **Step 4: Run frontend & parity tests**

Run: `python -m pytest tests/test_site_frontend.py tests/test_js_parity.py -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 6**

```bash
git add site/ tests/test_site_frontend.py
git commit -m "feat(pwa): build zero-build mobile PWA interface, SVG charts, and bootstrap data"
```

---

### Task 7: Documentation (`AGENTS.md`, `README.md`) & End-to-End Verification

**Files:**
- Modify: `AGENTS.md`, `README.md`

- [ ] **Step 1: Rewrite `AGENTS.md` and `README.md` for open-source public PWA**

- `AGENTS.md`: remove QQ Mail rules; codify open-source zero-secret, capital-agnostic cloud engine, `[异常]` red-banner transparency, Main Board only, 3–5 picks, `【未验证】`, 15% drawdown, and plain vernacular rules.
- `README.md`: include public mobile link & Add-to-Home-Screen guide, 2-step GitHub admin activation (make repo Public + set Pages source to GitHub Actions), optional free Cloudflare custom-domain acceleration guide for domestic no-VPN access, local tests + JS parity + offline backtest commands, MIT license & compliance disclaimer.

- [ ] **Step 2: Run full verification suite**

Run:
```powershell
python -m pytest -v
python -c "import glob, yaml; [yaml.safe_load(open(p, encoding='utf-8')) for p in glob.glob('.github/workflows/*.yml')]; print('YAML OK')"
node --check site/js/engine.js; node --check site/js/storage.js; node --check site/js/charts.js; node --check site/js/app.js; node --check site/sw.js
python scripts/run_slot.py --slot weekend --dry-run
```
Also scan repository for `6400`, `@qq.com`, `MAIL_FROM`, `MAIL_CODE`, `CRON_TZ`, and banned AI clichés.
Expected: 100% PASS, zero leaks, zero AI clichés.

- [ ] **Step 3: Commit Task 7 and push `main` to `origin/main`**

```bash
git add AGENTS.md README.md
git commit -m "docs(oss): update AGENTS.md and README.md for public open-source mobile PWA"
git pull --rebase origin main
git push origin main
```
