"""Offline verification tests for the zero-build mobile PWA assets, SVG charts, and bootstrap JSONs."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from ashare.engine.reporting import BANNED_AI_PHRASES

REPO_ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = REPO_ROOT / "site"
CHARTS_JS_URL = (SITE_DIR / "js" / "charts.js").resolve().as_uri()


def test_pwa_assets_bootstrap_data_and_no_external_cdns() -> None:
    required_files = [
        "index.html",
        "manifest.webmanifest",
        "sw.js",
        "icons/icon.svg",
        "css/app.css",
        "js/engine.js",
        "js/backtest.js",
        "js/backtest_view.js",
        "js/today_view.js",
        "js/storage.js",
        "js/charts.js",
        "js/app.js",
        "data/manifest.json",
        "data/latest.json",
        "data/today_feed.json",
        "data/news_feed.json",
        "data/public_track.json",
        "data/tracked_quotes.json",
        "data/stocks_index.json",
        "data/backtest/index.json",
    ]
    for rel in required_files:
        fp = SITE_DIR / rel
        assert fp.exists(), f"Missing PWA asset: {rel}"

    # Valid JSON in manifest & bootstrap site/data/*.json
    web_manifest = json.loads((SITE_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert web_manifest["display"] == "standalone"
    assert web_manifest["start_url"].startswith("./")

    data_manifest = json.loads((SITE_DIR / "data" / "manifest.json").read_text(encoding="utf-8"))
    assert data_manifest["latest_status"] in ("ok", "error")
    pub_track = json.loads((SITE_DIR / "data" / "public_track.json").read_text(encoding="utf-8"))
    assert pub_track["unit_nav"] == 1.0

    # Zero external CDN script/stylesheet links in index.html
    html = (SITE_DIR / "index.html").read_text(encoding="utf-8")
    assert not re.search(r'<script[^>]+src=["\']https?://', html, flags=re.IGNORECASE)
    assert not re.search(r'<link[^>]+href=["\']https?://', html, flags=re.IGNORECASE)
    assert "不构成任何证券投资建议" in html

    # Zero banned AI clichés across all UI/live files (backtest monthly shards checked on metadata only),
    # and zero hardcoded 6400 across all UI & live site files (exempting historical market data under site/data/backtest/)
    for fp in SITE_DIR.rglob("*"):
        if fp.suffix in (".html", ".css", ".js", ".json", ".webmanifest"):
            rel_posix = fp.relative_to(SITE_DIR).as_posix()
            is_backtest_data = rel_posix.startswith("data/backtest/")
            is_market_index = rel_posix == "data/stocks_index.json"
            content = fp.read_text(encoding="utf-8")
            if not is_backtest_data:
                if not is_market_index:
                    assert "6400" not in content, f"Hardcoded 6400 found in {fp}"
                for phrase in BANNED_AI_PHRASES:
                    assert phrase not in content, f"Banned AI cliché '{phrase}' in {fp}"
            elif fp.name == "index.json":
                for phrase in BANNED_AI_PHRASES:
                    assert phrase not in content, f"Banned AI cliché '{phrase}' in {fp}"


def test_svg_charts_handles_zero_one_and_many_points_and_js_syntax() -> None:
    # Syntax-check all browser JS files via Node
    for rel in ("js/engine.js", "js/backtest.js", "js/backtest_view.js", "js/today_view.js", "js/storage.js", "js/charts.js", "js/app.js", "sw.js"):
        proc = subprocess.run(["node", "--check", str(SITE_DIR / rel)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"Syntax error in {rel}: {proc.stderr}"

    # Review Focus #3: charts.js MUST render valid SVG with zero NaN for 0, 1, and 25 points across 5 benchmarks
    script = f"""
    import {{ renderNavComparisonSvg }} from {json.dumps(CHARTS_JS_URL)};
    const s0 = renderNavComparisonSvg([], "000001", "上证指数", {{ darkMode: false }});
    const one = [{{ trade_date: "2026-12-25", unit_nav: 1.0, benchmarks: {{ "000001": {{ nav: 1.0, excess_pct: 0 }} }} }}];
    const s1 = renderNavComparisonSvg(one, "000001", "上证指数", {{ darkMode: true }});
    const many = Array.from({{ length: 25 }}, (_, i) => ({{
      trade_date: `2026-11-${{String(i + 1).padStart(2, "0")}}`,
      unit_nav: 1 + i * 0.005,
      benchmarks: {{
        "000001": {{ nav: 1 + i * 0.002, excess_pct: i * 0.3 }},
        "000300": {{ nav: 1 + i * 0.001, excess_pct: i * 0.4 }},
        "399001": {{ nav: 1 - i * 0.001, excess_pct: i * 0.6 }},
        "399006": {{ nav: 1 + i * 0.003, excess_pct: i * 0.2 }},
        "000688": {{ nav: 1 + i * 0.004, excess_pct: i * 0.1 }},
      }},
    }}));
    const s25 = renderNavComparisonSvg(many, "000688", "科创50", {{ darkMode: false }});
    console.log(JSON.stringify({{ s0, s1, s25 }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", check=False)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip())
    for key in ("s0", "s1", "s25"):
        svg = out[key]
        assert "<svg" in svg and "</svg>" in svg
        assert "NaN" not in svg
        assert "undefined" not in svg


def test_review_fixes_capital_input_step_and_sw_cache_key_hygiene() -> None:
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    sw_js = (SITE_DIR / "sw.js").read_text(encoding="utf-8")

    # Fix #4: capital form must use novalidate and step="any" (not step="100" min="100") so 2875 / 12345.67 work
    assert 'step="100" min="100"' not in app_js or 'id="capital-input"' not in app_js.split('step="100" min="100"')[0].splitlines()[-1]
    assert 'id="capital-form" novalidate' in app_js
    assert 'id="capital-input"' in app_js and 'step="any"' in app_js

    # Fix #2: capital-form must NOT silently wipe history/drawdown lock via initLocalAccount when account already exists
    assert "reset-account" in app_js

    # Fix #5: sw.js must check res.ok and strip query params when caching /data/*.json
    assert "res.ok" in sw_js
    assert "url.origin + url.pathname" in sw_js


def test_ux_polish_empty_chart_no_dashed_line_guide_sync_meta_and_etf_toggle() -> None:
    index_html = (SITE_DIR / "index.html").read_text(encoding="utf-8")
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    charts_js = (SITE_DIR / "js" / "charts.js").read_text(encoding="utf-8")
    storage_js = (SITE_DIR / "js" / "storage.js").read_text(encoding="utf-8")

    # 1. Empty 0-point chart must NOT render a dashed horizontal line cutting across text
    empty_svg = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            f"import {{ renderNavComparisonSvg }} from {json.dumps((SITE_DIR / 'js' / 'charts.js').resolve().as_uri())}; console.log(renderNavComparisonSvg([], '000001', '上证指数'));",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    assert "stroke-dasharray" not in empty_svg
    assert "暂无收盘净值曲线" in empty_svg
    assert "灰虚线=1.000起点" in charts_js

    # 2. Onboarding guide button + modal + collapsible card + sync-time hint (STAR ETF removed)
    assert 'id="btn-guide"' in index_html
    assert "openGuideModal" in app_js
    assert "getNextScheduledSlotText" in app_js
    assert "showEtfPanel" not in app_js
    assert 'data-tab="diagnose"' in index_html and "诊股" in index_html
    assert 'data-tab="boards"' not in index_html
    today_view_js = (SITE_DIR / "js" / "today_view.js").read_text(encoding="utf-8")
    assert "次日重点观察主板股" in today_view_js


def test_midday_quant_ui_controls_microstructure_and_sw_v4() -> None:
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    storage_js = (SITE_DIR / "js" / "storage.js").read_text(encoding="utf-8")
    sw_js = (SITE_DIR / "sw.js").read_text(encoding="utf-8")

    assert "enableMiddayTrading" in storage_js
    assert "enableMiddayTrading" in app_js
    assert "午盘买入建议" in app_js
    assert "micro_tag" in app_js or "microstructure" in app_js
    assert "ashare-pwa-shell-v19" in sw_js
    assert "./js/diagnose.js" in sw_js and "./js/diagnose_view.js" in sw_js
    assert "url.origin !== self.location.origin" in sw_js

    # Sticky overlap regression guard: .capital-bar must NOT hardcode sticky top offset under variable-height .topbar
    css = (SITE_DIR / "css" / "app.css").read_text(encoding="utf-8")
    cap_block = css.split(".capital-bar {", 1)[1].split("}", 1)[0]
    assert "position: sticky" not in cap_block
    assert "top: 55px" not in cap_block


def test_mobile_backtest_ui_charts_cross_year_sw_v6_and_scoped_guards() -> None:
    backtest_view_js = SITE_DIR / "js" / "backtest_view.js"
    backtest_index = SITE_DIR / "data" / "backtest" / "index.json"
    assert backtest_view_js.exists(), "Missing site/js/backtest_view.js"
    assert backtest_index.exists(), "Missing site/data/backtest/index.json"

    for rel in ("js/backtest.js", "js/backtest_view.js"):
        proc = subprocess.run(["node", "--check", str(SITE_DIR / rel)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"Syntax error in {rel}: {proc.stderr}"

    # Verify charts.js cross-year YYYY-MM-DD, same-year MM-DD, custom emptyTitle/emptySubtitle + XML escaping
    script = f"""
    import {{ renderNavComparisonSvg }} from {json.dumps(CHARTS_JS_URL)};
    const emptyCustom = renderNavComparisonSvg([], "000001", "上证指数", {{
      emptyTitle: "填写本金后<立即>回测",
      emptySubtitle: "支持任意金额 & 区间",
    }});
    const crossYear = renderNavComparisonSvg([
      {{ trade_date: "2025-12-26", unit_nav: 1.0, benchmarks: {{ "000001": {{ nav: 1.0, excess_pct: 0 }} }} }},
      {{ trade_date: "2026-12-25", unit_nav: 1.12, benchmarks: {{ "000001": {{ nav: 1.05, excess_pct: 7 }} }} }},
    ], "000001", "上证指数");
    const sameYear = renderNavComparisonSvg([
      {{ trade_date: "2026-06-01", unit_nav: 1.0, benchmarks: {{ "000001": {{ nav: 1.0, excess_pct: 0 }} }} }},
      {{ trade_date: "2026-08-31", unit_nav: 1.05, benchmarks: {{ "000001": {{ nav: 1.02, excess_pct: 3 }} }} }},
    ], "000001", "上证指数");
    console.log(JSON.stringify({{ emptyCustom, crossYear, sameYear }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout.strip())
    assert "填写本金后&lt;立即&gt;回测" in out["emptyCustom"]
    assert "支持任意金额 &amp; 区间" in out["emptyCustom"]
    assert "<立即>" not in out["emptyCustom"]
    assert ">2025-12-26<" in out["crossYear"] and ">2026-12-25<" in out["crossYear"]
    assert ">06-01<" in out["sameYear"] and ">08-31<" in out["sameYear"]

    # Verify sw.js v9 + independent BACKTEST_CACHE v2 + route priority before generic /data/ + old ?v= cleanup
    sw_js = (SITE_DIR / "sw.js").read_text(encoding="utf-8")
    assert "ashare-pwa-shell-v19" in sw_js
    assert "ashare-backtest-pack-v3" in sw_js
    assert sw_js.index("/data/backtest/") < sw_js.index('url.pathname.includes("/data/")')
    assert "./js/backtest.js" in sw_js and "./js/backtest_view.js" in sw_js

    # Verify backtest_view.js renders clean no-parentheses labels, independent #backtest-form, <details>, and honest disclaimer
    bv_url = backtest_view_js.resolve().as_uri()
    bv_script = f"""
    import {{ renderVerifySegmentedTabs, renderBacktestSubTab }} from {json.dumps(bv_url)};
    const tabsHtml = renderVerifySegmentedTabs("backtest");
    const formHtml = renderBacktestSubTab({{
      index: {{ start_date: "2026-11-02", end_date: "2026-12-25", updated_at_bj: "2026-12-26 15:30:00", trading_days: ["2026-11-02", "2026-12-25"], months: [] }},
      form: {{ capital: "18888", startDate: "2026-11-02", endDate: "2026-12-25", preset: "3m", benchmark: "000001", commissionRate: "0.0005", free5: false, maxPositions: 2, entryMode: "close_t" }},
      loading: false,
      error: "",
      result: null,
      showAllTrades: false,
      manifest: {{ latest_trade_date: "2026-12-25", benchmarks_meta: {{ "000001": {{ name: "上证指数" }} }} }},
      settings: {{ theme: "light" }},
    }});
    console.log(JSON.stringify({{ tabsHtml, formHtml }}));
    """
    proc2 = subprocess.run(["node", "--input-type=module", "-e", bv_script], capture_output=True, text=True, encoding="utf-8", check=True)
    bv_out = json.loads(proc2.stdout.strip())
    assert ">前向模拟验证<" in bv_out["tabsHtml"] and ">历史回测<" in bv_out["tabsHtml"]
    assert "（" not in bv_out["tabsHtml"] and "(" not in bv_out["tabsHtml"]
    assert 'id="backtest-form"' in bv_out["formHtml"]
    assert 'id="backtest-capital-input"' in bv_out["formHtml"]
    assert "<details" in bv_out["formHtml"]
    assert ">次日开盘<" in bv_out["formHtml"] and ">收盘对照<" in bv_out["formHtml"]
    assert "东财板块四阶段" in bv_out["formHtml"] and "11:35" in bv_out["formHtml"]

    # Verify app.js uses dedicated shard loader & guards number inputs from change-triggered renderAll
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    assert "fetchBacktestShard" in app_js and "fetchBacktestIndex" in app_js
    assert "renderVerifySegmentedTabs" in app_js and "renderBacktestSubTab" in app_js

    # Verify index.json schema + zero banned AI phrases in backtest metadata
    idx_data = json.loads(backtest_index.read_text(encoding="utf-8"))
    assert idx_data["schema_version"] == 1
    assert len(idx_data.get("trading_days") or []) >= 2
    assert len(idx_data.get("months") or []) >= 1
    for m in idx_data["months"]:
        assert (SITE_DIR / "data" / "backtest" / m["file"]).exists()


def test_task6_expandable_params_pill_drawdown_mode_badges_and_live_views() -> None:
    css = (SITE_DIR / "css" / "app.css").read_text(encoding="utf-8")
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    sw_js = (SITE_DIR / "sw.js").read_text(encoding="utf-8")
    bv_url = (SITE_DIR / "js" / "backtest_view.js").resolve().as_uri()

    # 1. CSS pure open/close pill toggle for expandable 参数设置
    assert ".bt-adv-summary" in css
    assert ".bt-adv-pill-open" in css and ".bt-adv-pill-close" in css
    assert ".bt-advanced[open]" in css

    # 2. SW cache v9 / v2 synced with app.js cache eviction
    assert 'SHELL_CACHE = "ashare-pwa-shell-v19"' in sw_js
    assert 'BACKTEST_CACHE = "ashare-backtest-pack-v3"' in sw_js
    assert '"ashare-backtest-pack-v3"' in app_js
    assert '"ashare-backtest-pack-v1"' not in app_js

    # 3. Render backtest view with cooldown result + RISK_PAUSE / RISK_RESUME / breakeven / trailing badges
    bv_script = f"""
    import {{ renderBacktestSubTab }} from {json.dumps(bv_url)};
    const html = renderBacktestSubTab({{
      index: {{ start_date: "2025-12-26", end_date: "2026-12-25", trading_days: ["2025-12-26", "2026-12-25"], months: [] }},
      form: {{
        capital: "18888", startDate: "2025-12-26", endDate: "2026-12-25", preset: "1y",
        benchmark: "000300", commissionRate: "0.0005", free5: true, maxPositions: 2,
        entryMode: "open_t1", drawdownMode: "cooldown",
      }},
      loading: false,
      error: "",
      result: {{
        summary: {{
          start_date: "2025-12-26", end_date: "2026-12-25", trading_days_count: 242,
          benchmark_code: "000300", benchmark_name: "沪深300",
          total_return_pct: 12.34, benchmark_return_pct: -5.0, excess_return_pct: 17.34,
          max_drawdown_pct: 16.2, final_equity: 21218.78,
          win_rate_pct: 52.0, profit_loss_ratio: 1.65,
          total_fees_paid: 88.5, fee_drag_pct: 0.47,
          total_buys: 12, total_sells: 12, open_positions_count: 0,
          drawdown_mode: "cooldown", pause_events_count: 1, resume_events_count: 1,
          currently_buy_paused: false, triggered_drawdown_pause: true,
          underperformed_benchmark: false,
        }},
        navHistory: [
          {{ trade_date: "2025-12-26", unit_nav: 1.0, benchmarks: {{ "000300": {{ nav: 1.0, excess_pct: 0 }} }} }},
          {{ trade_date: "2026-12-25", unit_nav: 1.1234, benchmarks: {{ "000300": {{ nav: 0.95, excess_pct: 17.34 }} }} }},
        ],
        trades: [
          {{ trade_date: "2026-01-10", side: "BUY", code: "600584", name: "长电科技", shares: 200, exec_price: 48.0, fee_total: 4.9, net_amount: -9604.9, realized_pnl: 0, trigger_source: "open_t1", reason: "代理分90 次日开盘" }},
          {{ trade_date: "2026-01-15", side: "SELL", code: "600584", name: "长电科技", shares: 200, exec_price: 48.1, fee_total: 9.7, net_amount: 9610.3, realized_pnl: 5.4, trigger_source: "breakeven_exit", reason: "盘中触及保本线" }},
          {{ trade_date: "2026-01-22", side: "SELL", code: "002281", name: "光迅科技", shares: 100, exec_price: 98.0, fee_total: 10.0, net_amount: 9790.0, realized_pnl: 1500.0, trigger_source: "trailing_profit", reason: "盘中触及移动止盈" }},
          {{ trade_date: "2026-02-10", side: "RISK_PAUSE", code: "RISK", name: "回撤熔断", shares: 0, exec_price: 0.98, fee_total: 0, net_amount: 0, realized_pnl: 0, trigger_source: "risk_pause", reason: "回撤超15%触发熔断" }},
          {{ trade_date: "2026-03-05", side: "RISK_RESUME", code: "RISK", name: "冷静期重启", shares: 0, exec_price: 1.02, fee_total: 0, net_amount: 0, realized_pnl: 0, trigger_source: "risk_resume", reason: "冷静满10交易日自动重启" }},
        ],
      }},
      showAllTrades: false,
      advancedOpen: false,
      manifest: {{ latest_trade_date: "2026-12-25", benchmarks_meta: {{ "000300": {{ name: "沪深300" }} }} }},
      settings: {{ theme: "dark" }},
    }});
    console.log(html);
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", bv_script], capture_output=True, text=True, encoding="utf-8", check=True)
    html = proc.stdout
    assert "调参数 ▾" in html and "收起 ▴" in html
    assert 'id="backtest-drawdown-select"' in html
    assert ">冷静期重启<" in html and ">严格锁死<" in html and ">关闭熔断<" in html
    # Zero parentheses in form labels, options, summary, and buttons
    form_chunk = html.split('<form id="backtest-form"', 1)[1].split("</form>", 1)[0]
    assert "(" not in form_chunk and ")" not in form_chunk and "（" not in form_chunk and "）" not in form_chunk
    # Trade badges + cooldown summary alert
    assert ">保本<" in html and ">移动止盈<" in html and ">熔断<" in html and ">重启<" in html
    assert "冷静期自动重启 1 次" in html

    # 4. Live views in app.js wire drawdownMode, riskCfg replay, 4-index trend regime, trailing stages & cooldown progress
    assert "backtest-drawdown-select" in app_js
    assert "drawdownMode" in app_js
    assert "riskCfg: cfg.risk" in app_js
    assert "站上20日线" in app_js
    assert "移动止盈" in app_js and "已保本" in app_js and "高位锁利" in app_js
    assert "已冷静" in app_js
    assert "global_drawdown_pct" in app_js and "globalDrawdownPct" in app_js
    assert "8%回撤预警" in app_js

    # 5. Critical #2 & Important #6: formatRegimeBadge MUST read above_count / total_count (not nonexistent keys) & render in Verify tab
    assert "marketRegime.above_count" in app_js
    assert "marketRegime.total_count" in app_js
    verify_block = app_js.split("function renderVerifyTab()", 1)[1].split("function renderAll()", 1)[0]
    assert "formatRegimeBadge(" in verify_block


def test_backtest_run_animation_and_user_capital_default_sync() -> None:
    css = (SITE_DIR / "css" / "app.css").read_text(encoding="utf-8")
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    bv_url = (SITE_DIR / "js" / "backtest_view.js").resolve().as_uri()

    # 1. CSS tactile button press, spinner animation & result refresh pop animation
    assert ".btn-spinner" in css and "@keyframes btSpin" in css
    assert ".btn-bt-run.is-loading" in css and ".btn-bt-run.is-done" in css
    assert ".bt-result-card.is-loading" in css and ".bt-result-card.is-fresh" in css
    assert "@keyframes btResultPop" in css

    # 2. app.js paints loading frame before sync simulation & syncs user capital on every account capital change
    assert "function waitNextPaint()" in app_js
    assert "await waitNextPaint();" in app_js
    assert "syncBacktestCapitalWithUserAccount" in app_js
    assert app_js.count("syncBacktestCapitalWithUserAccount({ force: true, autoRerunIfVisible: true })") >= 5

    # 3. View renders loading spinner, done state, user capital quick chip (no hardcoded 6400, zero parentheses in form)
    bv_script = f"""
    import {{ renderBacktestSubTab }} from {json.dumps(bv_url)};
    const baseIndex = {{ start_date: "2025-12-26", end_date: "2026-12-25", trading_days: ["2025-12-26", "2026-12-25"], months: [] }};
    const baseManifest = {{ latest_trade_date: "2026-12-25", benchmarks_meta: {{ "000001": {{ name: "上证指数" }} }} }};
    const baseResult = {{
      summary: {{
        start_date: "2025-12-26", end_date: "2026-12-25", trading_days_count: 242,
        benchmark_code: "000001", benchmark_name: "上证指数",
        total_return_pct: 10.0, benchmark_return_pct: 2.0, excess_return_pct: 8.0,
        max_drawdown_pct: 6.5, final_equity: 22000,
        win_rate_pct: 55.0, profit_loss_ratio: 1.5,
        total_fees_paid: 50.0, fee_drag_pct: 0.25,
        total_buys: 6, total_sells: 6, open_positions_count: 0,
        drawdown_mode: "cooldown", pause_events_count: 0, resume_events_count: 0,
        currently_buy_paused: false, triggered_drawdown_pause: false,
        underperformed_benchmark: false,
      }},
      navHistory: [
        {{ trade_date: "2025-12-26", unit_nav: 1.0, benchmarks: {{ "000001": {{ nav: 1.0, excess_pct: 0 }} }} }},
        {{ trade_date: "2026-12-25", unit_nav: 1.1, benchmarks: {{ "000001": {{ nav: 1.02, excess_pct: 8.0 }} }} }},
      ],
      trades: [],
    }};
    const loadingHtml = renderBacktestSubTab({{
      index: baseIndex,
      form: {{ capital: "20000", startDate: "2025-12-26", endDate: "2026-12-25", preset: "1y", benchmark: "000001", commissionRate: "0.0005", free5: false, maxPositions: 2, entryMode: "close_t", drawdownMode: "cooldown" }},
      loading: true, error: "", result: baseResult, manifest: baseManifest, settings: {{ theme: "light" }},
      accountCapital: 20000, runSeq: 1, lastRunElapsedMs: 42, justCompleted: false,
    }});
    const doneHtml = renderBacktestSubTab({{
      index: baseIndex,
      form: {{ capital: "20000", startDate: "2025-12-26", endDate: "2026-12-25", preset: "1y", benchmark: "000001", commissionRate: "0.0005", free5: false, maxPositions: 2, entryMode: "close_t", drawdownMode: "cooldown" }},
      loading: false, error: "", result: baseResult, manifest: baseManifest, settings: {{ theme: "light" }},
      accountCapital: 20000, runSeq: 2, lastRunElapsedMs: 36, justCompleted: true,
    }});
    const noAccHtml = renderBacktestSubTab({{
      index: baseIndex,
      form: {{ capital: "", startDate: "2025-12-26", endDate: "2026-12-25", preset: "3m", benchmark: "000001", commissionRate: "0.0005", free5: false, maxPositions: 2, entryMode: "close_t", drawdownMode: "cooldown" }},
      loading: false, error: "", result: null, manifest: baseManifest, settings: {{ theme: "light" }},
      accountCapital: null, runSeq: 0, lastRunElapsedMs: null, justCompleted: false,
    }});
    console.log(JSON.stringify({{ loadingHtml, doneHtml, noAccHtml }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", bv_script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout)

    assert 'id="btn-bt-run"' in out["loadingHtml"]
    assert "btn-spinner" in out["loadingHtml"] and "正在测算历史行情…" in out["loadingHtml"]
    assert "bt-result-card is-loading" in out["loadingHtml"]
    assert 'data-bt-cap-user="1"' in out["loadingHtml"] and "我的本金 2万" in out["loadingHtml"]

    assert "btn-bt-run is-done" in out["doneHtml"] and "✓ 测算已刷新 · 再跑一次" in out["doneHtml"]
    assert "bt-result-card is-fresh" in out["doneHtml"]
    assert "已完成第 2 次测算 · 耗时 36ms" in out["doneHtml"]

    assert 'data-bt-cap-user="1"' not in out["noAccHtml"]
    assert "6400" not in out["noAccHtml"]
    for key in ("loadingHtml", "doneHtml", "noAccHtml"):
        form_chunk = out[key].split('<form id="backtest-form"', 1)[1].split("</form>", 1)[0]
        assert "(" not in form_chunk and ")" not in form_chunk and "（" not in form_chunk and "）" not in form_chunk


def test_trade_pnl_bars_svg_handles_edge_cases() -> None:
    script = f"""
    import {{ renderTradePnlBarsSvg }} from {json.dumps(CHARTS_JS_URL)};
    const s0 = renderTradePnlBarsSvg([], {{ darkMode: false }});
    const s1Pos = renderTradePnlBarsSvg([{{ return_pct: 12.34, realized_pnl: 1234, name: "光迅科技", trade_date: "2026-01-22" }}], {{ darkMode: false }});
    const s1Neg = renderTradePnlBarsSvg([{{ return_pct: -5.10, realized_pnl: -510, name: "长电科技", trade_date: "2026-01-25" }}], {{ darkMode: true }});
    const sZero = renderTradePnlBarsSvg([{{ return_pct: 0.0, realized_pnl: 0, name: "平盘股", trade_date: "2026-02-01" }}], {{ darkMode: false }});
    const sAllWin = renderTradePnlBarsSvg([
      {{ return_pct: 3.2, realized_pnl: 320 }},
      {{ return_pct: 18.5, realized_pnl: 1850 }},
      {{ return_pct: 7.4, realized_pnl: 740 }},
    ], {{ darkMode: false }});
    const sAllLoss = renderTradePnlBarsSvg([
      {{ return_pct: -2.1, realized_pnl: -210 }},
      {{ return_pct: -6.8, realized_pnl: -680 }},
    ], {{ darkMode: true }});
    const s55 = renderTradePnlBarsSvg(
      Array.from({{ length: 55 }}, (_, i) => ({{ return_pct: i % 3 === 0 ? (i % 15) + 1.5 : -((i % 6) + 0.8), realized_pnl: i % 3 === 0 ? 500 : -200 }})),
      {{ darkMode: true }}
    );
    console.log(JSON.stringify({{ s0, s1Pos, s1Neg, sZero, sAllWin, sAllLoss, s55 }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", check=False)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip())
    assert out["s0"] == ""
    for key in ("s1Pos", "s1Neg", "sZero", "sAllWin", "sAllLoss", "s55"):
        svg = out[key]
        assert "<svg" in svg and "</svg>" in svg, key
        assert "NaN" not in svg and "undefined" not in svg, key
        assert "(" not in svg and ")" not in svg and "（" not in svg and "）" not in svg, key
    assert "最高 +12.34%" in out["s1Pos"] and "盈 1 · 亏 0" in out["s1Pos"]
    assert "最差 -5.10%" in out["s1Neg"] and "盈 0 · 亏 1" in out["s1Neg"]
    assert "最高 +18.50%" in out["sAllWin"]
    assert "最差 -6.80%" in out["sAllLoss"]


def test_option_c_visual_trade_details_and_zero_at_sign() -> None:
    css = (SITE_DIR / "css" / "app.css").read_text(encoding="utf-8")
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    bv_src = (SITE_DIR / "js" / "backtest_view.js").read_text(encoding="utf-8")
    bv_url = (SITE_DIR / "js" / "backtest_view.js").resolve().as_uri()

    # 1. Zero "@" trade formatting in backtest_view.js & app.js
    assert "股 @ " not in bv_src
    assert "股 @ " not in app_js

    # 2. CSS classes for Option C visual trade details & toggle
    for cls in (".bt-trade-toggle", ".bt-round-card", ".bt-pnl-stack", ".bt-pnl-pct", ".bt-pnl-amt", ".bt-pnl-bar", ".bt-px"):
        assert cls in css, f"Missing CSS class {cls}"

    # 3. app.js wires tradeViewMode switcher & account tab % + colored sell price
    assert "backtestTradeViewMode" in app_js
    assert "data-bt-trade-view" in app_js
    assert "returnPct" in app_js or "costPrice" in app_js

    # 4. Render rounds & raw views and verify sell-price coloring, stacked % + same-color small amount, open positions & zero @
    bv_script = f"""
    import {{ renderBacktestSubTab }} from {json.dumps(bv_url)};
    const idx = {{ start_date: "2025-12-26", end_date: "2026-12-25", trading_days: ["2025-12-26", "2026-12-25"], months: [] }};
    const form = {{
      capital: "18888", startDate: "2025-12-26", endDate: "2026-12-25", preset: "1y",
      benchmark: "000300", commissionRate: "0.0005", free5: false, maxPositions: 2,
      entryMode: "close_t", drawdownMode: "cooldown",
    }};
    const res = {{
      summary: {{
        start_date: "2025-12-26", end_date: "2026-12-25", trading_days_count: 242,
        benchmark_code: "000300", benchmark_name: "沪深300",
        total_return_pct: 18.4, benchmark_return_pct: 3.1, excess_return_pct: 15.3,
        max_drawdown_pct: 11.2, final_equity: 22363.4,
        win_rate_pct: 66.7, profit_loss_ratio: 2.1,
        total_fees_paid: 62.0, fee_drag_pct: 0.33,
        total_buys: 5, total_sells: 3, open_positions_count: 2,
        drawdown_mode: "cooldown", pause_events_count: 1, resume_events_count: 1,
        currently_buy_paused: false, triggered_drawdown_pause: true,
        underperformed_benchmark: false,
      }},
      navHistory: [
        {{ trade_date: "2025-12-26", unit_nav: 1.0, benchmarks: {{ "000300": {{ nav: 1.0, excess_pct: 0 }} }} }},
        {{ trade_date: "2026-12-25", unit_nav: 1.184, benchmarks: {{ "000300": {{ nav: 1.031, excess_pct: 15.3 }} }} }},
      ],
      trades: [
        {{ trade_date: "2026-01-10", side: "BUY", code: "002281", name: "光迅科技", shares: 100, exec_price: 82.40, fee_total: 5.08, net_amount: 8245.08, realized_pnl: 0, trigger_source: "close_t", reason: "代理分90 情绪68" }},
        {{ trade_date: "2026-01-22", side: "SELL", code: "002281", name: "光迅科技", shares: 100, exec_price: 94.80, buy_date: "2026-01-10", buy_price: 82.40, cost_price: 82.4508, fee_total: 9.83, net_amount: 9470.17, realized_pnl: 1218.50, return_pct: 14.82, hold_trading_days: 9, had_corporate_action: false, cash_div_received: 0, trigger_source: "trailing_profit", reason: "盘中触及移动止盈" }},
        {{ trade_date: "2026-01-25", side: "BUY", code: "600584", name: "长电科技", shares: 200, exec_price: 48.00, fee_total: 5.10, net_amount: 9605.10, realized_pnl: 0, trigger_source: "close_t", reason: "代理分86 情绪60" }},
        {{ trade_date: "2026-01-27", side: "SELL", code: "600584", name: "长电科技", shares: 200, exec_price: 46.02, buy_date: "2026-01-25", buy_price: 48.00, cost_price: 48.0255, fee_total: 9.69, net_amount: 9194.31, realized_pnl: -396.00, return_pct: -4.35, hold_trading_days: 2, had_corporate_action: false, cash_div_received: 0, trigger_source: "stop_loss", reason: "盘中触发止损" }},
        {{ trade_date: "2026-02-05", side: "SELL", code: "600200", name: "除权测试股", shares: 750, exec_price: 13.78, buy_date: "2026-02-02", buy_price: 20.02, cost_price: 12.68, fee_total: 10.20, net_amount: 10324.80, realized_pnl: 845.00, return_pct: 8.45, hold_trading_days: 3, had_corporate_action: true, cash_div_received: 500.0, trigger_source: "close_exit", reason: "收盘跌破10日线" }},
        {{ trade_date: "2026-02-10", side: "RISK_PAUSE", code: "RISK", name: "回撤熔断", shares: 0, exec_price: 0.84, fee_total: 0, net_amount: 0, realized_pnl: 0, trigger_source: "risk_pause", reason: "回撤超15%触发熔断" }},
        {{ trade_date: "2026-03-01", side: "RISK_RESUME", code: "RISK", name: "冷静期重启", shares: 0, exec_price: 0.88, fee_total: 0, net_amount: 0, realized_pnl: 0, trigger_source: "risk_resume", reason: "冷静满10交易日自动重启" }},
      ],
      openPositions: [
        {{ code: "002463", name: "沪电股份", shares: 200, buy_date: "2026-12-22", buy_price: 38.50, cost_price: 38.525, last_close: 39.73, unrealized_pnl: 241.00, return_pct: 3.13, hold_trading_days: 3, trailing_stage: "initial", stop_loss: 36.20, had_corporate_action: false, cash_div_received: 0 }},
        {{ code: "600999", name: "当日新仓", shares: 300, buy_date: "2026-12-25", buy_price: 15.00, cost_price: 15.017, last_close: 14.98, unrealized_pnl: -11.10, return_pct: -0.25, hold_trading_days: 0, trailing_stage: "initial", stop_loss: 14.20, had_corporate_action: false, cash_div_received: 0 }},
      ],
    }};
    const manifest = {{ latest_trade_date: "2026-12-25", benchmarks_meta: {{ "000300": {{ name: "沪深300" }} }} }};
    const roundsHtml = renderBacktestSubTab({{ index: idx, form, result: res, manifest, settings: {{ theme: "dark" }}, tradeViewMode: "rounds" }});
    const rawHtml = renderBacktestSubTab({{ index: idx, form, result: res, manifest, settings: {{ theme: "light" }}, tradeViewMode: "raw" }});
    console.log(JSON.stringify({{ roundsHtml, rawHtml }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", bv_script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout)
    r_html = out["roundsHtml"]
    raw_html = out["rawHtml"]

    # Rounds view checks
    assert "@" not in r_html
    assert 'data-bt-trade-view="rounds"' in r_html and 'data-bt-trade-view="raw"' in r_html
    assert ">回合复盘<" in r_html and ">逐笔流水<" in r_html
    assert 'aria-label="逐笔盈亏柱状图"' in r_html
    assert "bt-round-card" in r_html and "bt-pnl-stack" in r_html and "bt-pnl-bar" in r_html
    # Profitable trade: bold +14.82%, same-color small +1,218.50元, red sell price 94.80
    assert "+14.82%" in r_html and "+1,218.50元" in r_html
    assert '<span class="bt-px up">94.80</span>' in r_html
    # Loss trade: bold -4.35%, same-color small -396.00元, green sell price 46.02
    assert "-4.35%" in r_html and "-396.00元" in r_html
    assert '<span class="bt-px down">46.02</span>' in r_html
    # Corporate action profitable trade: 含除权 badge + red sell price 13.78 (vs ex-div cost 12.68, not raw buy 20.02!)
    assert "含除权" in r_html and '<span class="bt-px up">13.78</span>' in r_html
    # Open positions: 持仓中, colored current prices, 当日开仓 for hold_trading_days == 0
    assert "持仓中" in r_html and "+3.13%" in r_html and "+241.00元" in r_html
    assert '<span class="bt-px up">39.73</span>' in r_html
    assert '<span class="bt-px down">14.98</span>' in r_html and "当日开仓" in r_html
    # Risk banners preserved
    assert ">熔断<" in r_html and ">重启<" in r_html

    # Raw view checks
    assert "@" not in raw_html
    assert "买 82.40元 · 100股" in raw_html
    assert '<span class="bt-px up">94.80元</span>' in raw_html
    assert '<span class="bt-px down">46.02元</span>' in raw_html
    assert "+14.82%" in raw_html and "+1,218.50元" in raw_html
    assert "-4.35%" in raw_html and "-396.00元" in raw_html


def test_review_fixes_option_c_open_pinned_null_guard_zero_sign_exdiv_cost_and_account_labels() -> None:
    bv_url = (SITE_DIR / "js" / "backtest_view.js").resolve().as_uri()
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")

    # Important #6: Account tab Chinese side labels, DIVIDEND split display, pending SELL badge-green, null guard
    assert '"DEPOSIT": "入金"' in app_js or 'DEPOSIT: "入金"' in app_js
    assert '"WITHDRAW": "出金"' in app_js or 'WITHDRAW: "出金"' in app_js
    assert '"DIVIDEND": "除权"' in app_js or 'DIVIDEND: "除权"' in app_js
    assert '"SYNC_AUDIT": "复盘"' in app_js or 'SYNC_AUDIT: "复盘"' in app_js
    assert 'o.side === "SELL" ? "badge-green" : "badge-red"' in app_js
    assert "function toFiniteNum(" in app_js

    script = f"""
    import {{ renderBacktestSubTab }} from {json.dumps(bv_url)};
    import {{ renderTradePnlBarsSvg }} from {json.dumps(CHARTS_JS_URL)};
    const idx = {{ start_date: "2026-01-01", end_date: "2026-12-25", trading_days: ["2026-01-01", "2026-12-25"], months: [] }};
    const form = {{ capital: "50000", startDate: "2026-01-01", endDate: "2026-12-25", preset: "1y", benchmark: "000001", commissionRate: "0.0005", free5: false, maxPositions: 2, entryMode: "close_t", drawdownMode: "cooldown" }};
    const manifest = {{ latest_trade_date: "2026-12-25", benchmarks_meta: {{ "000001": {{ name: "上证指数" }} }} }};

    // Important #1: 22 closed sells + 1 open position with showAllTrades: false
    const sells22 = Array.from({{ length: 22 }}, (_, i) => ({{
      trade_date: `2026-03-${{String((i % 28) + 1).padStart(2, "0")}}`,
      side: "SELL", code: `6000${{String(i).padStart(2, "0")}}`, name: `闭仓股${{i}}`,
      shares: 100, exec_price: 11.0, buy_date: "2026-02-01", buy_price: 10.0, cost_price: 10.01,
      fee_total: 5.5, net_amount: 1094.5, realized_pnl: 93.5, return_pct: 9.34,
      hold_trading_days: 5, had_corporate_action: false, cash_div_received: 0,
      trigger_source: "trailing_profit", reason: "移动止盈",
    }}));
    const res22 = {{
      summary: {{
        start_date: "2026-01-01", end_date: "2026-12-25", trading_days_count: 240,
        benchmark_code: "000001", benchmark_name: "上证指数",
        total_return_pct: 20.0, benchmark_return_pct: 5.0, excess_return_pct: 15.0,
        max_drawdown_pct: 5.0, final_equity: 60000, win_rate_pct: 100.0, profit_loss_ratio: 0,
        total_fees_paid: 100.0, fee_drag_pct: 0.2, total_buys: 23, total_sells: 22, open_positions_count: 1,
        drawdown_mode: "cooldown", pause_events_count: 0, resume_events_count: 0,
        currently_buy_paused: false, triggered_drawdown_pause: false, underperformed_benchmark: false,
      }},
      navHistory: [
        {{ trade_date: "2026-01-01", unit_nav: 1.0, benchmarks: {{ "000001": {{ nav: 1.0, excess_pct: 0 }} }} }},
        {{ trade_date: "2026-12-25", unit_nav: 1.2, benchmarks: {{ "000001": {{ nav: 1.05, excess_pct: 15.0 }} }} }},
      ],
      trades: sells22,
      openPositions: [{{
        code: "600888", name: "置顶持仓股", shares: 200, buy_date: "2026-12-20", buy_price: 20.00,
        cost_price: 12.68, last_close: 13.78, unrealized_pnl: 220.0, return_pct: 5.5,
        hold_trading_days: 4, trailing_stage: "initial", stop_loss: 12.0,
        had_corporate_action: true, cash_div_received: 100.0,
      }}],
    }};
    const html22 = renderBacktestSubTab({{ index: idx, form, result: res22, manifest, settings: {{ theme: "light" }}, showAllTrades: false, tradeViewMode: "rounds" }});

    // Important #2, #3, #5: null realized_pnl, tiny -0.50 loss with 0.00% return, corporate action cost display
    const resEdge = {{
      ...res22,
      summary: {{ ...res22.summary, total_sells: 3, open_positions_count: 0 }},
      trades: [
        {{ trade_date: "2026-04-01", side: "SELL", code: "600111", name: "空值单", shares: 100, exec_price: 10.0, net_amount: 1000.0, realized_pnl: null, trigger_source: "stop_loss", reason: "旧流水" }},
        {{ trade_date: "2026-04-02", side: "SELL", code: "600112", name: "微亏单", shares: 1000, exec_price: 50.0, buy_date: "2026-04-01", buy_price: 50.0, cost_price: 50.0005, net_amount: 49999.5, realized_pnl: -0.50, return_pct: 0.0, hold_trading_days: 1, had_corporate_action: false, trigger_source: "breakeven_exit", reason: "保本离场" }},
        {{ trade_date: "2026-04-03", side: "SELL", code: "600113", name: "除权单", shares: 750, exec_price: 13.78, buy_date: "2026-04-01", buy_price: 20.02, cost_price: 12.68, net_amount: 10324.8, realized_pnl: 845.0, return_pct: 8.45, hold_trading_days: 2, had_corporate_action: true, trigger_source: "close_exit", reason: "收盘跌破10日线" }},
      ],
      openPositions: [],
    }};
    const htmlEdge = renderBacktestSubTab({{ index: idx, form, result: resEdge, manifest, settings: {{ theme: "dark" }}, tradeViewMode: "rounds" }});

    // SVG Important #3 & Minor #1/#2/#3
    const svgTinyLoss = renderTradePnlBarsSvg([{{ return_pct: 0.0, realized_pnl: -0.50, name: "微亏" }}], {{ darkMode: false }});
    const svgFlat = renderTradePnlBarsSvg([{{ return_pct: -0.001, realized_pnl: 0.0, name: "平盘" }}], {{ darkMode: false }});
    const svg200 = renderTradePnlBarsSvg(Array.from({{ length: 200 }}, (_, i) => ({{ return_pct: i % 2 === 0 ? 4.0 : -2.0, realized_pnl: i % 2 === 0 ? 40 : -20 }})), {{ darkMode: false }});

    console.log(JSON.stringify({{ html22, htmlEdge, svgTinyLoss, svgFlat, svg200 }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout)

    # Important #1: 置顶持仓股 must be visible even when 22 closed trades exist & showAllTrades=False
    assert "置顶持仓股" in out["html22"]
    assert "除权成本 12.68" in out["html22"]

    # Important #2: null realized_pnl must NOT fabricate 0.00% or 0.00元
    cards_edge = out["htmlEdge"].rsplit("</svg>", 1)[1]
    null_card = cards_edge.split("空值单", 1)[1].split("bt-round-card", 1)[0]
    assert "0.00%" not in null_card and "0.00元" not in null_card
    assert ">--<" in null_card

    # Important #3: tiny -0.50 loss with 0.00% return must NOT render "+0.00%"
    tiny_card = cards_edge.split("微亏单", 1)[1].split("bt-round-card", 1)[0]
    assert "+0.00%" not in tiny_card
    assert '<div class="bt-pnl-pct down">0.00%</div>' in tiny_card
    assert '<div class="bt-pnl-amt down">-0.50元</div>' in tiny_card

    # Important #5: corporate action sell card must display 除权成本 12.68
    exdiv_card = cards_edge.split("除权单", 1)[1]
    assert "除权成本 12.68" in exdiv_card

    # SVG checks: tiny loss uses green down color (#16A34A), flat shows 平 1 and no -0.00%
    assert "#16A34A" in out["svgTinyLoss"] and "盈 0 · 亏 1" in out["svgTinyLoss"]
    assert "-0.00%" not in out["svgFlat"] and "平 1" in out["svgFlat"]
    # 200 bars must stay inside x >= 36 without overlapping
    rects = re.findall(r'<rect x="([0-9.]+)" y="([0-9.]+)" width="([0-9.]+)"', out["svg200"])
    bar_rects = [(float(x), float(y), float(w)) for x, y, w in rects[1:]]  # skip background rect
    assert len(bar_rects) == 200
    assert bar_rects[0][0] >= 35.9
    for idx_b in range(len(bar_rects) - 1):
        assert bar_rects[idx_b][0] + bar_rects[idx_b][2] <= bar_rects[idx_b + 1][0] + 0.05


def test_today_tab_redesign_cleanup_and_diagnose_view() -> None:
    tv_path = SITE_DIR / "js" / "today_view.js"
    dv_path = SITE_DIR / "js" / "diagnose_view.js"
    d_path = SITE_DIR / "js" / "diagnose.js"
    assert tv_path.exists(), "Missing site/js/today_view.js"
    assert dv_path.exists(), "Missing site/js/diagnose_view.js"
    assert d_path.exists(), "Missing site/js/diagnose.js"

    sw_js = (SITE_DIR / "sw.js").read_text(encoding="utf-8")
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    bv_js = (SITE_DIR / "js" / "backtest_view.js").read_text(encoding="utf-8")
    assert "./js/today_view.js" in sw_js
    assert "today_view.js" in app_js
    assert "news_feed.json" in app_js
    # Single slot pill hidden; no STAR ETF; no old boards tab; small-capital backtest chips only
    assert "items.length <= 1" in app_js or "items.length < 2" in app_js
    assert "renderStarEtfCardHtml" not in app_js
    assert "科创ETF" not in app_js
    assert "科创ETF" not in tv_path.read_text(encoding="utf-8")
    assert '"50000"' not in bv_js and '"100000"' not in bv_js
    assert '"5000"' in bv_js and '"20000"' in bv_js and '"30000"' in bv_js

    tv_url = tv_path.resolve().as_uri()
    dv_url = dv_path.resolve().as_uri()
    script = f"""
    import {{
      renderSentimentDashboardHtml,
      renderCompactBoardsCardHtml,
      renderNewsCardHtml,
      renderAfterhoursSummaryHtml,
    }} from {json.dumps(tv_url)};
    import {{ renderDiagnoseTabHtml }} from {json.dumps(dv_url)};

    const card = {{
      slot: "afterhours",
      status: "ok",
      target_trade_date: "2026-12-25",
      run_time_bj: "2026-12-25 21:29:06",
      data_time: "2026-12-25 16:11:57",
      summary: {{
        title: "普跌缩量冰点，明日先守空仓等企稳",
        headline: "收盘情绪 16/100 · 冰点退潮·空仓观望，今日行情与公开验证净值已结算。",
        subline: "下拉查看五大指数、情绪拆解、主线板块与明日计划",
      }},
      indices: {{
        "000001": {{ code: "000001", name: "上证指数", price: 3557.74, pct_chg: -0.72 }},
        "000300": {{ code: "000300", name: "沪深300", price: 3902.84, pct_chg: -0.68 }},
        "399001": {{ code: "399001", name: "深证成指", price: 10310.05, pct_chg: -1.6 }},
        "399006": {{ code: "399006", name: "创业板指", price: 2189.33, pct_chg: -2.18 }},
        "000688": {{ code: "000688", name: "科创50", price: 1234.62, pct_chg: -2.25 }},
      }},
      market_regime: {{
        regime: "bear",
        above_count: 0,
        total_count: 4,
        deep_bear_active: true,
        required_above: 3,
        label: "退潮空头",
        details: {{
          "000001": {{ close: 3557.74, ma20: 3610.0, above_ma20: false, ma60: 3680.0, above_ma60: false }},
          "000300": {{ close: 3902.84, ma20: 3980.0, above_ma20: false, ma60: 4050.0, above_ma60: false }},
          "399006": {{ close: 2189.33, ma20: 2290.0, above_ma20: false, ma60: 2350.0, above_ma60: false }},
          "000688": {{ close: 1234.62, ma20: 1290.0, above_ma20: false, ma60: 1320.0, above_ma60: false }},
        }},
      }},
      sentiment: {{
        applicable: true,
        score: 16.2,
        label: "冰点退潮（空仓观望）",
        components: {{
          breadth_25: 0.0, zt_net_12: 0.0, zb_rate_10: 3.68, prev_zt_8: 0.76,
          max_lbc_8: 4.0, promo_7: 2.26, volume_20: 3.42, margin_10: 2.06,
        }},
        metrics: {{
          up_count: 725, down_count: 4508, flat_count: 61, up_ratio_pct: 13.7,
          zt_count: 24, dt_count: 66, zb_count: 15, zb_rate_pct: 38.5,
          max_lbc: 4, lb2_plus_count: 7, promo_rate_pct: 11.3,
          prev_zt_cnt: 62, prev_zt_avg_pct: -1.43,
          sh_sz_turnover_yi: 12265.0, est_full_day_turnover_yi: 12265.0,
          avg_20d_turnover_yi: 15936.2, vol_ratio_20d: 0.77, rz_5d_pct: -0.88,
        }},
      }},
      drilled_boards: [
        {{ board_name: "稀土", pct_chg: 5.12, excess_pct: 5.84, limit_up_count: 1, stage: "走强", ths_hot_hit: true }},
        {{ board_name: "稀土永磁", pct_chg: 1.38, excess_pct: 2.1, limit_up_count: 2, stage: "过热", ths_hot_hit: true }},
      ],
      retreat_boards: [{{ board_name: "消费电子", pct_chg: -3.2 }}],
      lhb_highlights: [
        {{ code: "600392", name: "盛和资源", net_buy_yi: 1.45, days_on_list: 1, latest_date: "2026-12-25", latest_reason: "涨幅偏离值达7%" }},
        {{ code: "000888", name: "主板流出B", net_buy_yi: -0.82, days_on_list: 1, latest_date: "2026-12-25", latest_reason: "跌幅偏离值达7%" }},
      ],
      margin_info: {{ ok: true, trade_date: "2026-12-25", rzye_yi: 18234.5, rz_5d_pct: -0.88 }},
      top_news: [{{ title: "两天前旧快讯不应盖过最新周末快讯", time_bj: "2026-12-25 21:10:00", direction: "neutral", score: 0 }}],
      trades_today: [],
      next_day_plan: {{
        stance: "守住空仓防线，等放量企稳信号",
        checks: [
          {{ key: "regime", label: "趋势大门", passed: false, detail: "深熊强化（全线低于60日线）：0/4站上20日线，需满3/4才重启开仓" }},
          {{ key: "sentiment", label: "情绪大门", passed: false, detail: "当前 16 分，距尾盘线 45 分差 29 分" }},
          {{ key: "ecology", label: "封板与量能", passed: false, detail: "涨停24/跌停66 · 炸板率38.5% · 量能0.77倍" }},
        ],
        watch_points: ["09:26 竞价先看跌停家数能否收敛。"],
      }},
    }};

    const newsFeed = {{
      status: "ok",
      updated_at_bj: "2026-12-27 13:00:00",
      source: "eastmoney",
      summary: {{
        overall_score: 34, overall_direction: "bullish", overall_label: "偏多催化",
        bullish_count: 1, neutral_count: 0, bearish_count: 1,
        bullish_sectors: ["半导体"], bearish_sectors: ["航运港口"],
        market_impact_note: "最新消息面整体偏暖，资金催化集中在半导体。",
      }},
      items: [
        {{
          title: "央行降准叠加半导体国产突破", summary: "释放流动性并加速晶圆扩产。",
          time_bj: "2026-12-27 12:30:00", source: "eastmoney", is_major: true,
          score: 68, direction: "bullish", direction_label: "利多", impact_level: "强",
          scope: "大盘宏观", affected_sectors: ["半导体"], matched_signals: ["降准", "国产替代"],
          analysis_note: "命中降准信号，偏暖提振大盘风险偏好。",
        }},
      ],
    }};

    const dashHtml = renderSentimentDashboardHtml(card);
    const compactBoardsHtml = renderCompactBoardsCardHtml(card);
    const newsAllHtml = renderNewsCardHtml({{ card, newsFeed, filter: "all", now: new Date("2026-12-27T05:05:00Z") }});
    const afterHtml = renderAfterhoursSummaryHtml({{
      card,
      evalRes: {{ hasAccount: true, liveEquity: 10250.5, liveUnitNav: 1.025, affordableTop5: [], defensiveSingleSlot: false }},
      publicTrack: {{ unit_nav: 1.0, drawdown_pct: 0.0, nav_history: [] }},
      manifest: {{ benchmarks_meta: {{ "000001": {{ name: "上证指数" }} }} }},
      verTag: "【未验证】",
      account: {{ initialCapital: 10000, cash: 10250.5, positions: [], buyPaused: false, pauseTradingDays: 0, peakUnitNav: 1.025 }},
      settings: {{ benchmark: "000001" }},
      newsFeed,
      newsFilter: "all",
      now: new Date("2026-12-27T05:05:00Z"),
    }});

    const diagEmptyHtml = renderDiagnoseTabHtml({{
      codeInput: "", mode: "close", loading: false, error: "", result: null,
      history: [{{ code: "600584", name: "长电科技" }}],
    }});
    const diagResultHtml = renderDiagnoseTabHtml({{
      codeInput: "600584", mode: "close", loading: false, error: "",
      quickChips: [], history: [{{ code: "600584", name: "长电科技" }}],
      result: {{
        code: "600584", name: "长电科技", mode: "close",
        price: 21.0, pctChg: 5.0, quoteTime: "2026-12-25 14:35:00",
        verdictCode: "BUY_QUALIFIED", verdictLabel: "符合实盘开仓条件",
        verdictTone: "up", verdictSummary: "主板硬红线全通过，得分86.5达标，大盘与板块均处进攻期。",
        canBuy: true, score: 86.5, scoreThreshold: 72,
        scoreBreakdown: [
          {{ label: "趋势与量能形态", value: 30, max: 30, note: "均线多头/放量突破" }},
          {{ label: "折算换手率", value: 20, max: 20, note: "8.4%" }},
        ],
        board: {{ board_name: "半导体", stage: "走强", main_rank: 2, in_live_pool: true }},
        hardChecks: [{{ label: "沪深主板校验", status: "pass", detail: "60/00主板合规" }}],
        gateChecks: [{{ label: "大盘趋势大门", status: "pass", detail: "3/4站上20日线" }}],
        warningHints: [{{ label: "5日乖离率", status: "warn", detail: "BIAS5 +8.6%，严守追高上限" }}],
        levels: {{ ref_price: 21.0, max_buy_price: 21.32, stop_loss: 20.0, breakeven_trigger_price: 22.26, take_profit: 0, abandon_rule: "突破追高上限则放弃" }},
        sizing: {{ hasAccount: true, eligible: true, shares: 200, cash_needed: 4209.2, rt_fee_pct: 0.0028, reason: "" }},
        technicals: {{ ma5: 20.2, ma10: 19.6, ma20: 18.8, high10: 20.8, volRatio5d: 1.55, estTurnoverRate: 8.4, estTurnoverYi: 3.7, mainNetInflowYi: 0.25, lhbNetBuyYi: 0.35, atr14Pct: 3.8, bias5Pct: 4.0, bias10Pct: 7.1 }},
        holdingCheck: null,
        missingDataLabels: [],
      }},
    }});

    console.log(JSON.stringify({{ dashHtml, compactBoardsHtml, newsAllHtml, afterHtml, diagEmptyHtml, diagResultHtml }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout)

    # Today cleanup assertions:
    assert "全部板块" not in out["afterHtml"]
    assert 'data-goto-tab="boards"' not in out["afterHtml"]
    assert "今日账户结算战报" not in out["afterHtml"]
    assert "科创ETF" not in out["afterHtml"]
    assert "稀土" in out["compactBoardsHtml"] and "消费电子" in out["compactBoardsHtml"]
    assert "盛和资源" in out["afterHtml"] and "龙虎榜主板近5日主力净额" in out["afterHtml"]

    # Restored Today/sentiment/breadth/news/afterhours regression assertions (Important #5):
    assert "/ 100" in out["dashHtml"] and "45" in out["dashHtml"] and "82" in out["dashHtml"]
    for comp in ("涨跌家数比", "涨跌停净差", "炸板率", "昨涨停溢价", "最高连板", "连板晋级率", "两市成交量能", "两融5日变动"):
        assert comp in out["dashHtml"]
    assert "））" not in out["dashHtml"]
    assert "breadth-bar" in out["dashHtml"]
    assert "涨 725" in out["dashHtml"] and "跌 4508" in out["dashHtml"] and "平 61" in out["dashHtml"]
    assert "涨停 / 跌停 / 炸" not in out["dashHtml"]
    assert "炸板" in out["dashHtml"] and "炸板率 38.5%" in out["dashHtml"]
    assert "最高 4 连板 · 7只连板" in out["dashHtml"] and "7连板" not in out["dashHtml"]
    assert "两融 1.82万亿 · 5日" in out["dashHtml"]
    assert "央行降准叠加半导体国产突破" in out["newsAllHtml"]
    assert "两天前旧快讯" not in out["newsAllHtml"]
    assert "偏多催化" in out["newsAllHtml"] and "+34" in out["newsAllHtml"]
    for piece in ("上证指数", "沪深300", "深证成指", "创业板指", "科创50", "趋势大门", "情绪大门", "封板与量能", "深熊强化"):
        assert piece in out["afterHtml"], f"Missing '{piece}' in afterhours HTML"
    assert "function getLatestManifestTs(" in app_js
    assert 'state.manifest.news_status === "error"' in app_js
    # Critical #2 & Important #4 guards in app.js
    assert "diagnoseReqSeq" in app_js
    assert "market_regime?.regime" in app_js
    assert 'referrerPolicy: "no-referrer"' in d_path.read_text(encoding="utf-8")

    # Diagnose UI assertions:
    assert 'id="diagnose-code-input"' in out["diagEmptyHtml"] and "600584" in out["diagEmptyHtml"]
    assert "符合实盘开仓条件" in out["diagResultHtml"]
    assert "86.5" in out["diagResultHtml"]
    assert "200股" in out["diagResultHtml"]
    assert "BIAS5 +8.6%" in out["diagResultHtml"]
    for key in ("dashHtml", "compactBoardsHtml", "newsAllHtml", "afterHtml", "diagEmptyHtml", "diagResultHtml"):
        assert "NaN" not in out[key] and "undefined" not in out[key]
        assert "@" not in out[key]


def test_diagnose_ui_redesign_and_name_search_autocomplete() -> None:
    """RED->GREEN tests for redesigned Diagnose UI (SVG ring, 2-row bars, collapsed passed accordion, name autocomplete)."""
    dv_url = (SITE_DIR / "js" / "diagnose_view.js").resolve().as_uri()
    css = (SITE_DIR / "css" / "app.css").read_text(encoding="utf-8")
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")

    script = f"""
    import {{ renderDiagnoseTabHtml, renderDiagnoseSuggestHtml }} from {json.dumps(dv_url)};

    const suggestHtml = renderDiagnoseSuggestHtml([
      {{ code: "600584", name: "长电科技", py: "cdkj", boardLabel: "沪主板", allowed: true }},
      {{ code: "300750", name: "宁德时代", py: "ndsd", boardLabel: "创业板", allowed: false }},
    ], 0, "长电");
    const suggestLoadingHtml = renderDiagnoseSuggestHtml([], -1, "长电", {{ loadingIndex: true }});
    const suggestPinyinEmptyHtml = renderDiagnoseSuggestHtml([], -1, "zzzzz", {{ loadingIndex: false }});
    const suggestCnEmptyHtml = renderDiagnoseSuggestHtml([], -1, "未知新股", {{ loadingIndex: false }});

    const baseRes = {{
      code: "600584", name: "长电科技", mode: "close",
      price: 48.45, pctChg: -4.32, quoteTime: "2026-12-25 16:14:00",
      verdictCode: "WATCH_ONLY", verdictLabel: "暂不满足开仓 · 先观望",
      verdictTone: "warn", verdictSummary: "个股通过硬红线与排雷，但尚未满足：所属板块主线阶段、量化打分（≥72分）。",
      canBuy: false, score: 30.5, scoreThreshold: 72,
      scoreBreakdown: [
        {{ label: "趋势与量能形态", value: 0.0, max: 30, note: "均线偏弱/形态一般" }},
        {{ label: "折算换手健康度", value: 10.5, max: 20, note: "2.4%" }},
        {{ label: "主力净流入占比", value: 10.0, max: 20, note: "中性计分" }},
      ],
      board: {{ board_name: "汽车电子", stage: "非当前主线前排", main_rank: 99, in_live_pool: false }},
      hardChecks: [
        {{ label: "沪深主板校验", status: "pass", detail: "60/00 沪深主板合规" }},
        {{ label: "三合一排雷", status: "pass", detail: "无减持解禁预亏" }},
      ],
      gateChecks: [
        {{ label: "大盘趋势大门", status: "pass", detail: "3/4站上20日线" }},
        {{ label: "所属板块主线阶段", status: "fail", detail: "不在今日前排主线进攻池" }},
        {{ label: "量化打分（≥72分）", status: "fail", detail: "当前 30.5 分" }},
      ],
      warningHints: [{{ label: "当日上影偏长", status: "warn", detail: "上影线 3.2%" }}],
      levels: {{ ref_price: 48.45, max_buy_price: 49.18, stop_loss: 46.03, breakeven_trigger_price: 51.36, take_profit: 0, abandon_rule: "突破追高上限则放弃" }},
      sizing: {{ hasAccount: true, eligible: false, shares: 0, cash_needed: 0, rt_fee_pct: 0, reason: "当前未触发买入" }},
      technicals: {{ ma5: 49.2, ma10: 50.1, ma20: 47.8, high10: 52.0, volRatio5d: 0.88, estTurnoverRate: 2.4, estTurnoverYi: 15.2, mainNetInflowYi: null, lhbNetBuyYi: null, atr14Pct: 3.1, bias5Pct: -1.5, bias10Pct: -3.3 }},
      holdingCheck: null,
      missingDataLabels: [],
    }};

    const mixedHtml = renderDiagnoseTabHtml({{
      codeInput: "长电科技", mode: "close", loading: false, error: "",
      result: baseRes, history: [{{ code: "600584", name: "长电科技" }}, {{ code: "600519", name: "贵州茅台" }}], indexCount: 5581,
    }});
    const middayModeHtml = renderDiagnoseTabHtml({{
      codeInput: "长电科技", mode: "midday", loading: false, error: "",
      result: {{ ...baseRes, mode: "midday", scoreThreshold: 76 }}, history: [], indexCount: 5581,
    }});
    const allPassHtml = renderDiagnoseTabHtml({{
      codeInput: "600584", mode: "close", loading: false, error: "",
      result: {{
        ...baseRes,
        verdictCode: "BUY_QUALIFIED", verdictLabel: "符合实盘开仓条件", verdictTone: "up",
        canBuy: true, score: 86.5,
        gateChecks: [{{ label: "大盘趋势大门", status: "pass", detail: "3/4站上20日线" }}],
        warningHints: [],
      }},
      history: [], indexCount: 5581,
    }});
    const allFailHtml = renderDiagnoseTabHtml({{
      codeInput: "300750", mode: "close", loading: false, error: "",
      result: {{
        ...baseRes,
        code: "300750", name: "宁德时代", verdictCode: "HARD_REJECT", verdictLabel: "硬红线否决 · 禁止买入", verdictTone: "down",
        hardChecks: [{{ label: "沪深主板校验", status: "fail", detail: "非沪深主板" }}],
        gateChecks: [], warningHints: [],
      }},
      history: [], indexCount: 5581,
    }});

    console.log(JSON.stringify({{ suggestHtml, suggestLoadingHtml, suggestPinyinEmptyHtml, suggestCnEmptyHtml, mixedHtml, middayModeHtml, allPassHtml, allFailHtml }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout)

    # 1. Name/pinyin autocomplete dropdown (including loading & accurate empty-state copy)
    assert "长电科技" in out["suggestHtml"] and "沪主板" in out["suggestHtml"]
    assert "宁德时代" in out["suggestHtml"] and "创业板" in out["suggestHtml"] and "禁买" in out["suggestHtml"]
    assert "is-active" in out["suggestHtml"] and 'id="diag-opt-0"' in out["suggestHtml"]
    assert "正在载入" in out["suggestLoadingHtml"]
    assert "按回车将尝试实时查询" not in out["suggestPinyinEmptyHtml"]
    assert "按回车将尝试实时查询" in out["suggestCnEmptyHtml"]

    # 2. Search input, plain-language scenario segmented toggle + dynamic hint, and pure history strip with one-tap clear
    mh = out["mixedHtml"]
    mdh = out["middayModeHtml"]
    assert 'inputmode="numeric"' not in mh
    assert 'id="diag-suggest-box"' in mh
    assert 'id="btn-diag-clear"' in mh
    assert "diag-segmented" in mh
    assert "尾盘标准 · 72分" in mh and "午盘防骗炮 · 76分" in mh
    assert "尾盘5维" not in mh and "午盘6维" not in mh
    assert "14:30 尾盘与盘后复盘" in mh
    assert "11:35 午间看盘" in mdh and "防骗炮" in mdh
    assert "历史记录" in mh and 'id="btn-diag-clear-history"' in mh and "贵州茅台" in mh
    assert "快捷诊股" not in mh
    assert 'id="btn-diag-clear-history"' not in mdh  # hidden cleanly when history is empty
    assert "diag-quick-strip" in mh

    # 3. SVG circular score ring & 2-row dimension progress bars (zero broken sent-bar-wrap/sent-comp-bar)
    assert "diag-ring-svg" in mh and "<svg" in mh
    assert "差 41.5 分" in mh
    assert "diag-dim-item" in mh and "diag-dim-track" in mh and "diag-dim-fill" in mh
    assert "sent-bar-wrap" not in mh and "sent-comp-bar" not in mh and "sent-needle" not in mh

    # 4. Default-collapsed passed checklist across mixed / all-pass / all-fail states
    assert '<details class="diag-passed-details">' in mh
    assert '<details class="diag-passed-details" open' not in mh
    assert "3 项已通过" in mh
    assert "所属板块主线阶段" in mh and "当日上影偏长" in mh
    assert "超门槛 +14.5" in out["allPassHtml"]
    assert "全部通过" in out["allPassHtml"] and '<details class="diag-passed-details">' in out["allPassHtml"]
    assert '<details class="diag-passed-details">' not in out["allFailHtml"]

    # 5. 2x2 price matrix + disclaimer + zero NaN/undefined
    assert "diag-price-grid" in mh
    assert "不构成任何证券投资建议" in mh
    for k in ("suggestHtml", "suggestLoadingHtml", "suggestPinyinEmptyHtml", "suggestCnEmptyHtml", "mixedHtml", "middayModeHtml", "allPassHtml", "allFailHtml"):
        assert "NaN" not in out[k] and "undefined" not in out[k]

    # 6. CSS hygiene & app.js retryable lazy loading + IME-safe Tab-out ARIA + instant clear history + time-based default mode
    for cls in (".diag-ring-svg", ".diag-dim-item", ".diag-dim-track", ".diag-dim-fill", ".diag-segmented", ".diag-mode-hint", ".diag-history-clear", ".diag-suggest-box", ".diag-passed-details", ".diag-price-grid"):
        assert cls in css, f"Missing CSS class {cls}"
    assert "prefers-reduced-motion" in css
    assert "ensureStocksIndexLoaded" in app_js
    assert "stocksIndexFailedAt" in app_js
    assert "aria-expanded" in app_js and "aria-activedescendant" in app_js
    assert "keyCode !== 229" in app_js
    assert "updateDiagnoseSuggestDropdown" in app_js
    assert "resolveStockQuery" in app_js
    assert "getDefaultDiagnoseMode" in app_js
    assert "btn-diag-clear-history" in app_js


def test_safari_apple_touch_icon_and_pwa_png_icons() -> None:
    """Verify iOS Safari apple-touch-icon and PWA PNG icons exist, are valid opaque PNGs, and are wired in HTML/manifest/SW."""
    import struct

    def read_png_header(path: Path) -> tuple[int, int, int]:
        raw = path.read_bytes()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} is not a valid PNG"
        width, height, _bit_depth, color_type = struct.unpack(">IIBB", raw[16:26])
        return width, height, color_type

    apple_icon = SITE_DIR / "icons" / "apple-touch-icon.png"
    root_apple_icon = SITE_DIR / "apple-touch-icon.png"
    icon_192 = SITE_DIR / "icons" / "icon-192.png"
    icon_512 = SITE_DIR / "icons" / "icon-512.png"
    fav_32 = SITE_DIR / "icons" / "favicon-32.png"
    for p in (apple_icon, root_apple_icon, icon_192, icon_512, fav_32):
        assert p.exists(), f"Missing icon: {p.name}"
    assert (SITE_DIR / ".nojekyll").exists(), "Missing site/.nojekyll"

    # iOS home screen icons MUST be opaque RGB (color_type == 2) so iOS doesn't paint black corners
    w180, h180, ct180 = read_png_header(apple_icon)
    assert (w180, h180, ct180) == (180, 180, 2)
    assert read_png_header(root_apple_icon) == (180, 180, 2)
    w192, h192, ct192 = read_png_header(icon_192)
    assert (w192, h192, ct192) == (192, 192, 2)
    w512, h512, ct512 = read_png_header(icon_512)
    assert (w512, h512, ct512) == (512, 512, 2)
    w32, h32, _ = read_png_header(fav_32)
    assert (w32, h32) == (32, 32)

    html = (SITE_DIR / "index.html").read_text(encoding="utf-8")
    assert 'rel="apple-touch-icon"' in html and "./apple-touch-icon.png?v=2" in html
    assert "./icons/favicon-32.png" in html

    # iOS "Open as Web App" manifest MUST use PNG-only icons with pure "purpose": "any" (no SVG, no combined "any maskable")
    manifest = json.loads((SITE_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))
    icons = manifest.get("icons", [])
    assert not any(it.get("type") == "image/svg+xml" for it in icons), "Remove SVG from manifest icons for iOS Safari compatibility"
    assert not any(it.get("purpose") == "any maskable" for it in icons), "Split 'any' and 'maskable' purposes for iOS Safari compatibility"
    any_png_sizes = {it.get("sizes") for it in icons if it.get("type") == "image/png" and it.get("purpose") == "any"}
    assert {"180x180", "192x192", "512x512"}.issubset(any_png_sizes)

    sw_js = (SITE_DIR / "sw.js").read_text(encoding="utf-8")
    assert "./apple-touch-icon.png" in sw_js
    assert "./icons/apple-touch-icon.png" in sw_js
    assert "./icons/icon-192.png" in sw_js
    assert 'req.mode === "navigate"' in sw_js and "manifest.webmanifest" in sw_js


def test_etf_diagnose_view_3dec_and_suggest_badge() -> None:
    """RED->GREEN test for ETF diagnose view: 3-decimal prices, ETF badge in autocomplete, exempt fee note, and ETF tech grid."""
    dv_url = (SITE_DIR / "js" / "diagnose_view.js").resolve().as_uri()
    css = (SITE_DIR / "css" / "app.css").read_text(encoding="utf-8")

    script = f"""
    import {{ renderDiagnoseTabHtml, renderDiagnoseSuggestHtml }} from {json.dumps(dv_url)};

    const suggestHtml = renderDiagnoseSuggestHtml([
      {{ code: "510300", name: "沪深300ETF华泰柏瑞", py: "hs300etfhtbr", boardLabel: "沪ETF", allowed: true, assetType: "etf" }},
      {{ code: "600584", name: "长电科技", py: "cdkj", boardLabel: "沪主板", allowed: true, assetType: "stock" }},
    ], 0, "沪深300");

    const etfRes = {{
      code: "512480", name: "半导体ETF国联安", mode: "close",
      assetType: "etf", priceDecimals: 3, limitPct: 10,
      price: 1.235, prevClose: 1.195, pctChg: 3.35, quoteTime: "2026-12-25 14:35:00",
      verdictCode: "BUY_QUALIFIED", verdictLabel: "符合 ETF 诊股开仓条件",
      verdictTone: "up", verdictSummary: "ETF 专属口径体检通过，尾盘标准得分 86.0 达标。",
      canBuy: true, score: 86.0, scoreThreshold: 72,
      scoreBreakdown: [
        {{ label: "趋势与均线结构", value: 30, max: 30, note: "均线完美多头" }},
        {{ label: "量价突破与回踩", value: 30, max: 30, note: "放量突破" }},
        {{ label: "主力资金净流入", value: 14, max: 20, note: "+0.35亿" }},
        {{ label: "成交活跃与流动性", value: 12, max: 20, note: "均额3.2亿 · 温和放量" }},
      ],
      board: {{ board_name: "沪市股票/主题ETF", stage: "ETF专属口径", main_rank: 99, in_live_pool: true }},
      hardChecks: [{{ label: "ETF 品种校验", status: "pass", detail: "沪市场内 ETF（免印花税）" }}],
      gateChecks: [{{ label: "ETF 量化打分（≥72分）", status: "pass", detail: "当前 86.0 分" }}],
      warningHints: [],
      levels: {{ ref_price: 1.235, max_buy_price: 1.254, stop_loss: 1.198, breakeven_trigger_price: 1.309, take_profit: 0, abandon_rule: "突破追高上限(1.254)则放弃" }},
      sizing: {{ hasAccount: true, eligible: true, shares: 2000, cash_needed: 2475.0, rt_fee_pct: 0.0010, reason: "" }},
      technicals: {{ ma5: 1.210, ma10: 1.180, ma20: 1.120, high10: 1.225, volRatio5d: 1.45, estTurnoverRate: 0.9, estTurnoverYi: 4.5, prev5AvgTurnoverYi: 3.2, mainNetInflowYi: 0.35, lhbNetBuyYi: null, atr14Pct: 2.8, bias5Pct: 2.1, bias10Pct: 4.7 }},
      holdingCheck: null,
      missingDataLabels: [],
    }};

    const etfHtml = renderDiagnoseTabHtml({{
      codeInput: "半导体ETF国联安", mode: "close", loading: false, error: "",
      result: etfRes, history: [], indexCount: 7419, stockCount: 5579, etfCount: 1840,
    }});

    const nonEquityHtml = renderDiagnoseTabHtml({{
      codeInput: "科创债ETF博时", mode: "close", loading: false, error: "",
      result: {{
        ...etfRes,
        code: "551000", name: "科创债ETF博时", price: 102.080, pctChg: -0.15, limitPct: 10,
        verdictCode: "ETF_NON_EQUITY", verdictLabel: "现金/固收 ETF · 不套波段模型", verdictTone: "warn",
        verdictSummary: "该标的属货币/债券类 ETF，不套用短线波段打分与买点判断。",
        canBuy: false, score: 0, scoreBreakdown: [], gateChecks: [],
        sizing: {{ hasAccount: true, eligible: false, shares: 0, cash_needed: 0, rt_fee_pct: 0, reason: "货币/债券类 ETF 属现金或固收工具" }},
        technicals: {{ ...etfRes.technicals, prev5AvgTurnoverYi: 0.48 }},
      }},
      history: [], indexCount: 7419, stockCount: 5579, etfCount: 1840,
    }});

    console.log(JSON.stringify({{ suggestHtml, etfHtml, nonEquityHtml }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout)

    assert "is-etf" in out["suggestHtml"] and "沪ETF" in out["suggestHtml"]
    eh = out["etfHtml"]
    assert "5579 股" in eh and "1840 ETF" in eh
    assert "搜股票/ETF名称、拼音或代码" in eh
    assert "1.235" in eh and "1.254" in eh and "1.198" in eh and "1.309" in eh
    assert "1.210 / 1.180" in eh and "1.120 / 1.225" in eh
    assert "ETF 尾盘打分明细" in eh
    assert "免印花税" in eh
    assert "近5日均额 / 涨跌停" in eh and "3.20亿 / ±10%" in eh
    assert "近5日龙虎榜" not in eh
    assert ".diag-suggest-board.is-etf" in css

    # Review Important #2 & Minor #3: ETF_NON_EQUITY hides swing score ring, score breakdown, and stop-loss levels card; prev5 shows 2 decimals
    neh = out["nonEquityHtml"]
    assert "现金/固收 ETF · 不套波段模型" in neh
    assert "diag-ring-svg" not in neh
    assert "ETF 尾盘打分明细" not in neh
    assert "条件单参考点位" not in neh
    assert "0.48亿 / ±10%" in neh


def test_today_boards_seamless_bottom_toggle_and_sw_v17() -> None:
    """RED->GREEN test: Today boards card expands seamlessly with a bottom toggle button (no mid-list <details>)."""
    tv_url = (SITE_DIR / "js" / "today_view.js").resolve().as_uri()
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    css = (SITE_DIR / "css" / "app.css").read_text(encoding="utf-8")
    sw_js = (SITE_DIR / "sw.js").read_text(encoding="utf-8")

    script = f"""
    import {{ renderCompactBoardsCardHtml, renderAfterhoursSummaryHtml }} from {json.dumps(tv_url)};
    const boards8 = Array.from({{ length: 8 }}, (_, i) => ({{
      board_code: `BK000${{i + 1}}`,
      board_name: `测试板块${{i + 1}}`,
      stage: i === 2 ? "过热" : "震荡/观察",
      pct_chg: 5.0 - i * 0.5,
      excess_pct: 4.5 - i * 0.4,
      limit_up_count: i === 0 ? 2 : 0,
      ths_hot_hit: i < 2,
    }}));
    const card8 = {{
      slot: "afterhours",
      status: "ok",
      target_trade_date: "2026-12-25",
      data_time: "2026-12-25 16:15:00",
      summary: {{ title: "复盘", headline: "测试" }},
      indices: {{}},
      sentiment: {{ applicable: true, score: 50, label: "震荡", metrics: {{}} }},
      drilled_boards: boards8,
      retreat_boards: [{{ board_name: "退潮板块A" }}],
      lhb_highlights: [],
    }};
    const card4 = {{ ...card8, drilled_boards: boards8.slice(0, 4) }};

    const collapsed = renderCompactBoardsCardHtml(card8, {{ showAllBoards: false }});
    const expanded = renderCompactBoardsCardHtml(card8, {{ showAllBoards: true }});
    const exact4 = renderCompactBoardsCardHtml(card4, {{ showAllBoards: false }});
    const afterExpanded = renderAfterhoursSummaryHtml({{
      card: card8,
      evalRes: {{ hasAccount: false, affordableTop5: [], defensiveSingleSlot: false }},
      publicTrack: {{ unit_nav: 1.0, nav_history: [] }},
      manifest: {{ benchmarks_meta: {{}} }},
      showAllBoards: true,
    }});
    console.log(JSON.stringify({{ collapsed, expanded, exact4, afterExpanded }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout)

    # Collapsed: boards 1..4 visible, 5..8 hidden, no <details>, bottom button says 展开全部 8 个下钻板块
    col = out["collapsed"]
    assert "boards-more-details" not in col and "<details" not in col
    assert "测试板块1" in col and "测试板块4" in col
    assert "测试板块5" not in col and "测试板块8" not in col
    assert 'id="btn-today-toggle-boards"' in col
    assert "展开全部 8 个下钻板块" in col
    assert col.index("测试板块4") < col.index('id="btn-today-toggle-boards"')

    # Expanded: all 8 boards rendered seamlessly BEFORE the toggle button, button text changes to 收起板块
    exp = out["expanded"]
    assert "boards-more-details" not in exp and "<details" not in exp
    for i in range(1, 9):
        assert f"测试板块{i}" in exp
    assert exp.index("测试板块4") < exp.index("测试板块5") < exp.index("测试板块8") < exp.index('id="btn-today-toggle-boards"')
    assert ">收起板块<" in exp
    assert exp.index('id="btn-today-toggle-boards"') < exp.index("退潮避坑")

    # <= 4 boards: no toggle button at all
    assert 'id="btn-today-toggle-boards"' not in out["exact4"]

    # Afterhours wrapper passes showAllBoards through
    assert "测试板块8" in out["afterExpanded"] and ">收起板块<" in out["afterExpanded"]

    # Wiring & CSS cleanup & SW v17
    assert "todayShowAllBoards" in app_js and "btn-today-toggle-boards" in app_js
    assert ".boards-more-details" not in css and ".boards-more-summary" not in css
    assert 'SHELL_CACHE = "ashare-pwa-shell-v19"' in sw_js






