# 诊股界面重设计与名称检索 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Redesign the entire mobile Diagnose tab UI for high readability and add instant Chinese name / pinyin / code autocomplete backed by a compact static A-share index.

**Architecture:** Pure-Python stdlib generator builds `site/data/stocks_index.json` (`[[code, name, py], ...]`) from Eastmoney `datacenter-web` and refreshes it best-effort in `afterhours`. Browser `diagnose.js` loads the index lazily and performs zero-latency ranked matching with a `datacenter-web` fallback, while `diagnose_view.js` + `app.css` render a cohesive SVG score ring, two-row dimension progress bars, collapsed-by-default passed checklist, and 2×2 trade-level matrix without breaking IME typing.

**Tech Stack:** Pure Python 3 (stdlib + `requests`), zero-build ES Modules (`site/js/*.js`), CSS custom properties (`site/css/app.css`), Service Worker (`site/sw.js`), `pytest` + Node.js ESM tests.

**Spec:** `docs/superpowers/specs/2026-12-27-diagnose-ui-name-search-design.md`

## Global Constraints

- Zero new external Python dependencies (`requirements.txt` stays `requests>=2.31.0`).
- Zero external CDN links, zero paid LLM APIs, zero credentials or user-data upload.
- Zero AI clichés (`BANNED_AI_PHRASES`), zero hardcoded `6400` in UI/code files, A-share red-up / green-down, preserve non-investment-advice disclaimer.
- All browser external `fetch()` calls use `referrerPolicy: "no-referrer"`.
- CSS transitions name explicit properties (never `transition: all`) and honor `prefers-reduced-motion: reduce`.
- Bump `SHELL_CACHE` to `"ashare-pwa-shell-v13"`.

## Review Focus

1. **IME composition safety**: Typing Chinese pinyin into `#diagnose-code-input` must NEVER trigger `renderAll()`, only targeted `#diag-suggest-box` DOM updates so mobile/desktop IME is never interrupted.
2. **Stale / missing `stocks_index.json`**: If the static index fails to load or is still fetching, autocomplete still matches user holdings/candidates/history, and submitting a Chinese stock name falls back cleanly to `datacenter-web` exact lookup without crashing.
3. **Full-width / whitespace stock names**: Names like `"万  科Ａ"` or `"*ＳＴ华微"` must normalize cleanly to `"万科A"` / `"*ST华微"` with accurate pinyin initials (`"wka"`, `"sthw"`).
4. **All-pass / all-fail / missing-data checklist states**: Collapsible passed-items accordion handles 0 issues (all passed), 0 passed (all failed/missing), and mixed states cleanly with no empty headers or broken counts.
5. **Mobile dark & light contrast / 360px overflow**: SVG score ring, two-row dimension bars, segmented mode toggle, suggestion dropdown, and 2×2 price matrix stay crisp with zero horizontal overflow at 360px–480px in both themes.

---

### Task 1: Pure-Python Full A-Share Stock Index Generator & Auto-Refresh

**Files:**
- Create: `src/ashare/sources/stock_index.py`
- Create: `scripts/update_stocks_index.py`
- Modify: `scripts/run_slot.py`
- Generate: `site/data/stocks_index.json`
- Test: `tests/test_stock_index.py`

**Interfaces:**
- Produces:
  - `normalize_stock_name(raw: str) -> str`
  - `to_pinyin_initials(text: str) -> str`
  - `build_stocks_index_payload(rows: Iterable[Mapping[str, Any]], updated_at_bj: str) -> dict[str, Any]`
  - `fetch_all_a_stock_index(updated_at_bj: str = "") -> dict[str, Any]`

- [ ] **Step 1: Write failing tests in `tests/test_stock_index.py`** for name normalization (`"万  科Ａ"` -> `"万科A"`), pinyin initials (`长电科技 -> cdkj`, `贵州茅台 -> gzmt`, `宁德时代 -> ndsd`, `中芯国际 -> zxgj`, `赣锋锂业 -> gfly`, `厦门钨业 -> xmwy`, `重庆啤酒 -> cqpj`, `*ST华微 -> sthw`), dedup/sorting/filtering of invalid codes in `build_stocks_index_payload`.
- [ ] **Step 2: Run `python -m pytest tests/test_stock_index.py -v`** and verify RED.
- [ ] **Step 3: Implement `src/ashare/sources/stock_index.py`, `scripts/update_stocks_index.py`, and degradable `afterhours` hook in `scripts/run_slot.py`.**
- [ ] **Step 4: Run `python scripts/update_stocks_index.py` to generate real `site/data/stocks_index.json`** and verify >= 5,000 stocks including `600584`, `600519`, `300750`, `688981`, `920992`.
- [ ] **Step 5: Run `python -m pytest tests/test_stock_index.py -v`** and verify GREEN.

### Task 2: Browser Stock Name / Pinyin / Code Search & Resolution (`diagnose.js` + `app.js`)

**Files:**
- Modify: `site/js/diagnose.js`
- Modify: `site/js/app.js`
- Test: `tests/test_js_parity.py`

**Interfaces:**
- Produces in `site/js/diagnose.js`:
  - `getStockBoardTag(code) -> { label: string, allowed: boolean }`
  - `searchStockIndex(query, indexItems, { extraItems, limit }) -> Array<{ code, name, py, boardLabel, allowed }>`
  - `resolveStockQuery(rawQuery, { indexItems, extraItems, signal, allowRemote }) -> Promise<{ code, name } | null>`
  - `searchStockByNameRemote(query, signal) -> Promise<Array<{ code, name, py }>>`
- Consumes in `site/js/app.js`: lazy fetch of `./data/stocks_index.json`, IME-safe live dropdown `#diag-suggest-box`, keyboard navigation (`ArrowDown`/`ArrowUp`/`Enter`/`Escape`), clear button, and name/pinyin submission inside `runStockDiagnosis`.

- [ ] **Step 1: Write failing Node-backed tests in `tests/test_js_parity.py`** covering `getStockBoardTag`, `searchStockIndex` (Chinese name, substring, pinyin initials, code prefix, Main-Board tie-breaking, fallback `extraItems`), and `resolveStockQuery` (exact code, exact name, pinyin, empty/unknown input).
- [ ] **Step 2: Run `python -m pytest tests/test_js_parity.py -k stock_name_search -v`** and verify RED.
- [ ] **Step 3: Implement search/resolution exports in `site/js/diagnose.js` and wire lazy index loading + IME-safe suggestion box + keyboard/click handlers in `site/js/app.js`.**
- [ ] **Step 4: Run `python -m pytest tests/test_js_parity.py -k stock_name_search -v`** and verify GREEN.

### Task 3: Full Redesign of Diagnose View, CSS, and Service Worker (`diagnose_view.js` + `app.css` + `sw.js`)

**Files:**
- Modify: `site/js/diagnose_view.js`
- Modify: `site/css/app.css`
- Modify: `site/sw.js`
- Test: `tests/test_site_frontend.py`

**Interfaces:**
- Produces in `site/js/diagnose_view.js`:
  - `renderDiagnoseSuggestHtml(matches, activeIdx, query) -> string`
  - `renderDiagnoseTabHtml({ codeInput, mode, loading, error, result, quickChips, history, indexCount }) -> string`

- [ ] **Step 1: Write failing frontend tests in `tests/test_site_frontend.py`** verifying:
  - Search input is `type="text"` (no `inputmode="numeric"`), has `#diag-suggest-box`, and accepts name/pinyin/code.
  - Segmented control (`diag-segmented`) for close/midday mode.
  - SVG circular score ring (`<svg`, `diag-ring-svg`, no `NaN`) + threshold indicator + gap/surplus copy.
  - Two-row dimension breakdown (`diag-dim-item`, `diag-dim-track`, `diag-dim-fill`) with zero broken `.sent-comp-bar` / `.sent-bar-wrap` references.
  - Tiered checklist: failed/missing/warn items shown above collapsed `<details class="diag-passed-details">` passed-items accordion; handles all-pass, all-fail, and mixed states cleanly.
  - 2×2 price matrix (`diag-price-grid`), disclaimer text, `ashare-pwa-shell-v13`, explicit CSS transitions + `prefers-reduced-motion`.
- [ ] **Step 2: Run `python -m pytest tests/test_site_frontend.py -v`** and verify RED on new assertions.
- [ ] **Step 3: Rewrite `site/js/diagnose_view.js`, replace `.diag-*` styles in `site/css/app.css`, and bump `site/sw.js` to `ashare-pwa-shell-v13`.**
- [ ] **Step 4: Run full `python -m pytest -q` and `node --check` on all JS files** and verify 100% GREEN.

### Task 4: Whole-Branch Independent Code Review, Deployment, and Live Mobile Browser QA

- [ ] **Step 1: Dispatch fresh read-only senior reviewer subagent (`Model: "pro"`)** using `code-reviewer.md` over full branch diff.
- [ ] **Step 2: Fix any Critical / Important review findings with RED→GREEN tests and re-run full `pytest` + `node --check`.**
- [ ] **Step 3: Fast-forward merge `feat/diagnose-ui-name-search` into `main`, push to GitHub, verify GitHub Pages deployment succeeds.**
- [ ] **Step 4: Dispatch fresh `browser` subagent (`Model: "flash"`)** to verify live `https://lovins051120-hub.github.io/ashare-cloud-assistant/` on mobile (`390x844`) in both light and dark modes: search by Chinese name (`长电科技`, `茅台`, `宁德`), pinyin (`cdkj`), inspect rendered SVG score ring + dimension bars + collapsed/expanded passed checklist + 0 console/CORS errors + 0 horizontal overflow, and visually inspect the screenshot before reporting completion.
