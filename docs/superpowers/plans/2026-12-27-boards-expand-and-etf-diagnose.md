# 板块无缝展开与诊股支持全市场场内 ETF Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the awkward mid-list `<details>` toggle in the Today boards card with a seamless bottom toggle button matching Backtest trade details, and add full A-share on-exchange ETF search and dedicated ETF quantitative diagnosis with 100% Python ↔ JS parity.

**Architecture:** Extend `stock_index.py` to merge ~1,800+ Eastmoney on-exchange ETFs into `site/data/stocks_index.json` alongside A-shares; add mirrored ETF classification, 3-decimal limit/level calculations, stamp-duty-exempt sizing, and ETF close/midday scoring in `src/ashare/` and `site/js/engine.js`; update `site/js/diagnose.js`, `site/js/diagnose_view.js`, `site/js/today_view.js`, `site/js/app.js`, and `site/css/app.css`, then bump the PWA service worker cache version.

**Tech Stack:** Pure Python 3 (stdlib + `requests`), Zero-build browser ES Modules (`site/js/`), Node.js parity tests via `pytest`.

**Spec:** `docs/superpowers/specs/2026-12-27-boards-expand-and-etf-diagnose-design.md`

## Global Constraints

- Cloud automated screening and historical backtesting MUST remain 100% Main-Board (`60`/`00`) individual stocks only; ETF support is scoped strictly to the user-initiated `诊股` tab.
- Zero new Python dependencies (`requirements.txt` stays `requests>=2.31.0`); zero build toolchain for `site/`.
- 100% Python ↔ Node.js numerical parity for ETF helpers, limit/trade levels, fees, and scoring (`tests/test_js_parity.py`).
- All user copy uses everyday Simplified Chinese trader language (no AI clichés, A-share red-up/green-down, preserve `"不构成任何证券投资建议"`).
- No hardcoded `6400`; preserve fail-closed behavior on missing critical quote/kline data.

## Review Focus

- **ETF 3-decimal precision across EM & Tencent fallback**: `fetchTxStockQuote`, `calcLimitPrices`, `calcTradeLevels`, `calcSingleOrderSize`, and `diagnose_view.js` must preserve `0.001` precision for ETFs (`0.702`, `3.978`) rather than truncating to 2 decimals.
- **20% vs 10% ETF daily limits & exchange-limit precedence**: STAR/ChiNext ETFs (`588000`, `159915`) must compute ±20% limits (and prefer live exchange `f51`/`f52` or Tencent `parts[47]`/`parts[48]` when valid).
- **Cash/Bond ETF guardrail & OTC fund exclusion**: `511xxx`, `159001/159003/159005`, and bond/money ETFs (`551000 科创债ETF博时`) must return `ETF_NON_EQUITY` instead of swing-buy verdicts; `519xxx` OTC funds, `联接` feeder funds, and non-ETF funds (`510081`) must be rejected by the ETF index builder.
- **ETF search & stamp-duty-exempt fee parity**: Autocomplete must find ETFs by Chinese name (`沪深300`, `半导体`), pinyin (`kc50`, `hs300etf`), and code (`510300`, `520500`, `158000`); ETF sizing must set `sell_stamp_duty_rate = 0` and `transfer_fee_rate = 0` with identical Python/JS fee calculations.
- **Seamless Today boards toggle & slot switch reset**: Clicking `#btn-today-toggle-boards` must render all boards continuously with the toggle button at the bottom switching to `"收起板块"` in both `afterhours` and intraday `midday`/`close_decision` views, and reset to collapsed when switching slots.

---

### Task 1: Full-Market ETF Index Builder & Validator (`stock_index.py` + `stocks_index.json`)

**Files:**
- Modify: `src/ashare/sources/stock_index.py`
- Modify: `scripts/update_stocks_index.py`
- Modify: `tests/test_stock_index.py`
- Regenerate: `site/data/stocks_index.json`

**Interfaces:**
- Produces in `src/ashare/sources/stock_index.py`:
  - `is_etf_code(code: Any) -> bool`
  - `is_valid_market_code(code: Any) -> bool` (accepts A-share or on-exchange ETF codes)
  - `parse_em_fundcode_search_js(raw_text: str) -> list[dict[str, str]]`
  - `fetch_all_etf_index(session=None) -> list[dict[str, str]]`
  - `build_stocks_index_payload(rows, *, updated_at_bj="") -> dict[str, Any]` (now includes `stock_count`, `etf_count`, `count`, `items`)
  - `validate_stocks_index_payload(payload, *, existing_path=None, min_shsz=4500, min_bse=250, min_etf=800, max_shrink_ratio=0.10) -> tuple[bool, str]`

- [ ] **Step 1: Write failing tests in `tests/test_stock_index.py`**

Add tests for:
1. `test_is_etf_code_accepts_on_exchange_and_rejects_otc_and_stocks`: accepts `510300`, `511880`, `512480`, `513310`, `518880`, `520500`, `526000`, `530000`, `551000`, `563300`, `581000`, `588000`, `589000`, `158000`, `159915`; rejects `519001`, `501018`, `580001`, `161005`, `600519`, `000001`.
2. `test_parse_em_fundcode_search_js_filters_only_listed_etfs`: parses `var r = [...]`, keeps `510300 沪深300ETF华泰柏瑞` and `159915 创业板ETF易方达`, rejects `519001` (OTC), `510081 长盛动态精选混合` (no ETF in name), and `000311 沪深300ETF联接A` (`联接` / non-ETF code).
3. `test_build_and_validate_payload_with_etfs`: verifies `stock_count`, `etf_count`, `count == stock_count + etf_count`, and `validate_stocks_index_payload` rejects payloads with fewer than `min_etf` ETFs while passing complete SH/SZ + BSE + ETF payloads.

- [ ] **Step 2: Run targeted pytest to confirm RED**

Run: `python -m pytest tests/test_stock_index.py -v`
Expected: FAIL with `ImportError` / assertion failures.

- [ ] **Step 3: Implement ETF index parsing, fetching, merging, and validation in `src/ashare/sources/stock_index.py`**

- Add `_VALID_ETF_CODE_RE = re.compile(r"^(?:15[89]|51[0-35-8]|52\d|53\d|55\d|56\d|58[189])\d{3}$")` and `is_etf_code` / `is_valid_market_code`.
- Add `parse_em_fundcode_search_js(raw_text)` extracting `var r = ([...]);` and filtering `is_etf_code(code)` + `"ETF" in name.upper()` + `"联接" not in name`.
- Add `fetch_all_etf_index(session)` fetching `https://fund.eastmoney.com/js/fundcode_search.js` via `fetch_text`.
- Update `fetch_all_a_stock_index` to merge SH/SZ A-shares + BSE A-shares + on-exchange ETFs; update `build_stocks_index_payload` to emit `stock_count` and `etf_count`; update `validate_stocks_index_payload` with `min_etf: int = 800`.
- Update `scripts/update_stocks_index.py` output message to report stock + ETF breakdown.

- [ ] **Step 4: Regenerate `site/data/stocks_index.json` and run tests**

Run: `python scripts/update_stocks_index.py` then `python -m pytest tests/test_stock_index.py -v`
Expected: `stocks_index.json` written with ~5,500+ A-shares and ~1,800+ ETFs; all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add src/ashare/sources/stock_index.py scripts/update_stocks_index.py tests/test_stock_index.py site/data/stocks_index.json
git commit -m "feat(diagnose): include full on-exchange ETFs in market search index"
```

---

### Task 2: Mirrored ETF Quantitative Model, Precision Limits, & Fee Parity (`src/ashare/` + `site/js/engine.js`)

**Files:**
- Modify: `src/ashare/sources/market.py`
- Modify: `src/ashare/engine/screener.py`
- Modify: `site/js/engine.js`
- Test: `tests/test_js_parity.py`

**Interfaces:**
- Produces in `src/ashare/sources/market.py` and `site/js/engine.js`:
  - `is_etf_code(code)` / `isEtfCode(code)`
  - `is_cash_or_bond_etf(code, name="")` / `isCashOrBondEtf(code, name = "")`
  - `is_etf_20pct(code, name="")` / `isEtf20Pct(code, name = "")`
  - `calc_limit_prices(prev_close, code, *, is_st=False, trade_date=None, st_change_date="2026-07-06", name="")` / `calcLimitPrices(prevClose, code, isSt = false, tradeDate = "", stChangeDate = "2026-07-06", name = "")` (3 decimals for ETFs, ±20% for STAR/ChiNext ETFs, ±10% for other ETFs)
- Produces in `src/ashare/engine/screener.py` and `site/js/engine.js`:
  - `build_etf_fees_cfg(fees_cfg)` / `buildEtfFeesCfg(feesCfg)` (`sell_stamp_duty_rate = 0.0`, `transfer_fee_rate = 0.0`)
  - `score_etf_close(...)` / `scoreEtfClose(...)` -> `{ score, components: { trend_30, pattern_30, fundflow_20, liquidity_20 }, tags }`
  - `score_etf_midday(...)` / `scoreEtfMidday(...)` -> `{ score, components: { micro_25, trend_25, pattern_20, fundflow_15, liquidity_15 }, tags }`
  - `calcTradeLevels({ ..., name = "", limitUpOverride = 0, limitDownOverride = 0 })` (uses 3 decimals for ETFs and honors valid live exchange limits)
  - `calcSingleOrderSize(refPrice, { ..., priceDecimals = 2 })`
  - `diagnoseSingleStock(...)` updated to return `assetType: "etf" | "stock"`, `priceDecimals: 3 | 2`, `limitPct: 10 | 20 | 30`, ETF hard checks (`5000万` 5-day avg turnover), `ETF_NON_EQUITY` guardrail, ETF close/midday scoring, stamp-duty-exempt sizing, and ETF holding checkups.

- [ ] **Step 1: Write failing parity and ETF diagnosis tests in `tests/test_js_parity.py`**

Add tests pinning:
1. Python ↔ JS exact parity on `is_etf_code`, `is_cash_or_bond_etf`, `calc_limit_prices` for `510300` (±10%, 3 dec), `588000` (±20%, 3 dec), `159915` (±20%, 3 dec), `build_etf_fees_cfg` (zero stamp duty + zero transfer fee), `score_etf_close`, and `score_etf_midday`.
2. `diagnoseSingleStock` scenarios:
   - Liquid uptrending equity ETF (`512480`, `price=1.235`, `avg5d=3亿`, `estTurnoverRate=0.9%` < 1.5%) passes hard checks, returns `assetType="etf"`, `priceDecimals=3`, `canBuy=true`, 3-decimal `levels`, and stamp-duty-exempt `sizing`.
   - Illiquid mini ETF (`avg5d=2000万` < 5000万) fails liquidity hard check (`BLOCKED_REDLINE`).
   - Cash/Bond ETF (`511880 银华日利ETF`, `551000 科创债ETF博时`, `159001 保证金货币ETF`) returns `verdictCode="ETF_NON_EQUITY"`, `canBuy=false`.
   - STAR/ChiNext ETF (`588000`, `159915`) uses live `limit_up`/`limit_down` when provided or ±20% fallback with 3-decimal precision.
   - Midday ETF diagnosis includes `micro_25` breakdown and midday vetoes.
   - Main-Board & ChiNext stock diagnosis (`600584`, `300750`) behavior remains completely unchanged.

- [ ] **Step 2: Run targeted pytest to confirm RED**

Run: `python -m pytest tests/test_js_parity.py -k "etf or diagnose" -v`
Expected: FAIL with missing ETF exports/functions.

- [ ] **Step 3: Implement mirrored ETF helpers and scoring in `src/ashare/sources/market.py`, `src/ashare/engine/screener.py`, and `site/js/engine.js`**

Follow the exact formulas and thresholds defined in Spec §4.3. Keep stock code paths untouched except optional default parameters.

- [ ] **Step 4: Run targeted pytest to confirm GREEN**

Run: `python -m pytest tests/test_js_parity.py -k "etf or diagnose" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/ashare/sources/market.py src/ashare/engine/screener.py site/js/engine.js tests/test_js_parity.py
git commit -m "feat(engine): add ETF quant diagnosis scoring, 3-decimal levels, and fee parity"
```

---

### Task 3: ETF Browser Fetcher, Autocomplete Tags, & Diagnose UI (`diagnose.js`, `diagnose_view.js`, `app.js`, `app.css`)

**Files:**
- Modify: `site/js/diagnose.js`
- Modify: `site/js/diagnose_view.js`
- Modify: `site/js/app.js`
- Modify: `site/css/app.css`
- Test: `tests/test_js_parity.py`

**Interfaces:**
- `site/js/diagnose.js`:
  - `getStockBoardTag(code)` returns `{ label, allowed, assetType }` (`沪ETF` / `深ETF` with `allowed: true, assetType: "etf"`).
  - `parseEmStockQuotePayload` parses `f51` (`limit_up`), `f52` (`limit_down`), and `price_decimals`.
  - `fetchTxStockQuote` preserves 3 decimals for ETFs (`isEtfCode(code)`) and parses `parts[47]` / `parts[48]` (`limit_up` / `limit_down`) and `price_decimals`.
  - `fetchStockDiagnosisData` skips stock-only endpoints (`ann`, `unlock`, `preloss`, `lhb`, `f10`) for ETFs and sets `dataStatus.* = { ok: true, source: "etf_na", error: "" }`.
- `site/js/diagnose_view.js`:
  - `renderDiagnoseTabHtml({ ..., stockCount, etfCount })` displays `已载入 X 股 · Y ETF`, formats prices/levels/MAs with `r.priceDecimals || 2`, displays ETF-specific score title, stamp-duty-exempt sizing note, and `近5日均额 / 涨跌停` in technical grid for ETFs.
  - `renderDiagnoseSuggestHtml` renders `.is-etf` badge style for ETF suggestions.

- [ ] **Step 1: Write failing tests in `tests/test_js_parity.py`**

Add Node.js assertions covering:
1. `getStockBoardTag("510300")` -> `{ label: "沪ETF", allowed: true, assetType: "etf" }`, `getStockBoardTag("159915")` -> `{ label: "深ETF", allowed: true, assetType: "etf" }`, `getStockBoardTag("520500")` -> `{ label: "沪ETF", allowed: true, assetType: "etf" }`.
2. `searchStockIndex` on real `site/data/stocks_index.json` finds `510300` for `"沪深300ETF"` / `"hs300etf"` / `"510300"`, finds `512480` for `"半导体ETF"`, finds `588000` for `"kc50"`.
3. `parseEmStockQuotePayload` parses `f51`/`f52`/`f59=3` into 3-decimal `price`, `limit_up`, `limit_down`, `price_decimals=3`.
4. `renderDiagnoseTabHtml` renders 3-decimal prices (`3.978`), `ETF 尾盘打分明细`, `免印花税`, `近5日均额 / 涨跌停`, and `已载入 X 股 · Y ETF`; `renderDiagnoseSuggestHtml` renders `is-etf` badge for ETFs.

- [ ] **Step 2: Run targeted pytest to confirm RED**

Run: `python -m pytest tests/test_js_parity.py -k "stock_index_search or diagnose_view or etf" -v`
Expected: FAIL.

- [ ] **Step 3: Implement changes in `site/js/diagnose.js`, `site/js/diagnose_view.js`, `site/js/app.js`, and `site/css/app.css`**

- Update `diagnose.js` quote/limit parsing, ETF tag, and ETF short-circuit fetch.
- Update `diagnose_view.js` 3-decimal formatting, ETF card labels, placeholder `"搜股票/ETF名称、拼音或代码"`, and `.is-etf` dropdown badge.
- Update `app.js` to track `stocksIndexMeta: { stockCount, etfCount }` when loading `stocks_index.json` and pass to `renderDiagnoseTabHtml`.
- Add `.diag-suggest-board.is-etf` styling in `site/css/app.css`.

- [ ] **Step 4: Run tests to confirm GREEN**

Run: `python -m pytest tests/test_js_parity.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add site/js/diagnose.js site/js/diagnose_view.js site/js/app.js site/css/app.css tests/test_js_parity.py
git commit -m "feat(diagnose): support ETF search autocomplete, 3-decimal quotes, and ETF view"
```

---

### Task 4: Seamless Today Boards Expand/Collapse + SW Bump (`today_view.js`, `app.js`, `app.css`, `sw.js`)

**Files:**
- Modify: `site/js/today_view.js`
- Modify: `site/js/app.js`
- Modify: `site/css/app.css`
- Modify: `site/sw.js`
- Test: `tests/test_js_parity.py`, `tests/test_site_frontend.py`

**Interfaces:**
- `renderCompactBoardsCardHtml(card, { title = "今日主线与资金复盘", includeLhb = true, showAllBoards = false } = {})`
- `renderAfterhoursSummaryHtml({ ..., showAllBoards = false })`
- DOM toggle button: `<button type="button" class="btn btn-ghost btn-sm" id="btn-today-toggle-boards" style="width:100%;margin-top:8px;">...</button>`

- [ ] **Step 1: Write failing tests in `tests/test_js_parity.py`**

Test `renderCompactBoardsCardHtml` and `renderAfterhoursSummaryHtml` with 8 drilled boards:
1. When `showAllBoards: false`: renders first 4 board rows, omits board #5–#8, contains `#btn-today-toggle-boards` with `"展开全部 8 个下钻板块"`, contains zero `<details class="boards-more-details">`.
2. When `showAllBoards: true`: renders all 8 board rows contiguously BEFORE `#btn-today-toggle-boards` (verify index of board #8 `<` index of `btn-today-toggle-boards`), button text is `"收起板块"`.
3. When `<= 4` boards: renders no toggle button.

- [ ] **Step 2: Run targeted pytest to confirm RED**

Run: `python -m pytest tests/test_js_parity.py -k "today_view or boards" -v`
Expected: FAIL.

- [ ] **Step 3: Implement seamless boards toggle in `site/js/today_view.js`, `site/js/app.js`, `site/css/app.css`, and bump `site/sw.js` to `ashare-pwa-shell-v17`**

- Replace `<details class="boards-more-details">` in `today_view.js` with flat board list + bottom `#btn-today-toggle-boards`.
- Wire `state.todayShowAllBoards` in `app.js` (pass into both `renderAfterhoursSummaryHtml` and intraday `renderCompactBoardsCardHtml`, toggle on `#btn-today-toggle-boards` click, reset to `false` on slot switch).
- Remove obsolete `.boards-more-details` / `.boards-more-summary` CSS in `site/css/app.css`.
- Bump `SHELL_CACHE` to `ashare-pwa-shell-v17` in `site/sw.js`.

- [ ] **Step 4: Run full verification suite**

Run: `python -m pytest -q` and `node --check` on all `site/js/*.js` + `site/sw.js`
Expected: 100% PASS, 0 syntax errors.

- [ ] **Step 5: Commit**

```bash
git add site/js/today_view.js site/js/app.js site/css/app.css site/sw.js tests/test_js_parity.py tests/test_site_frontend.py
git commit -m "feat(today): replace mid-list boards details with seamless bottom toggle button"
```
