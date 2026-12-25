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
        "js/storage.js",
        "js/charts.js",
        "js/app.js",
        "data/manifest.json",
        "data/latest.json",
        "data/today_feed.json",
        "data/public_track.json",
        "data/tracked_quotes.json",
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

    # Zero banned AI clichés and zero hardcoded 6400 across all site text files
    for fp in SITE_DIR.rglob("*"):
        if fp.suffix in (".html", ".css", ".js", ".json", ".webmanifest"):
            content = fp.read_text(encoding="utf-8")
            assert "6400" not in content, f"Hardcoded 6400 found in {fp}"
            for phrase in BANNED_AI_PHRASES:
                assert phrase not in content, f"Banned AI cliché '{phrase}' in {fp}"


def test_svg_charts_handles_zero_one_and_many_points_and_js_syntax() -> None:
    # Syntax-check all browser JS files via Node
    for rel in ("js/engine.js", "js/storage.js", "js/charts.js", "js/app.js", "sw.js"):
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

    # 2. Onboarding guide button + modal + collapsible card + sync-time hint + ETF toggle
    assert 'id="btn-guide"' in index_html
    assert "openGuideModal" in app_js
    assert "getNextScheduledSlotText" in app_js
    assert "showEtfPanel" in app_js and "showEtfPanel" in storage_js
    assert "收盘复盘·次日重点观察主板股" in app_js


def test_midday_quant_ui_controls_microstructure_and_sw_v4() -> None:
    app_js = (SITE_DIR / "js" / "app.js").read_text(encoding="utf-8")
    storage_js = (SITE_DIR / "js" / "storage.js").read_text(encoding="utf-8")
    sw_js = (SITE_DIR / "sw.js").read_text(encoding="utf-8")

    assert "enableMiddayTrading" in storage_js
    assert "enableMiddayTrading" in app_js
    assert "午盘买入建议" in app_js
    assert "micro_tag" in app_js or "microstructure" in app_js
    assert "ashare-pwa-shell-v5" in sw_js

    # Sticky overlap regression guard: .capital-bar must NOT hardcode sticky top offset under variable-height .topbar
    css = (SITE_DIR / "css" / "app.css").read_text(encoding="utf-8")
    cap_block = css.split(".capital-bar {", 1)[1].split("}", 1)[0]
    assert "position: sticky" not in cap_block
    assert "top: 55px" not in cap_block
