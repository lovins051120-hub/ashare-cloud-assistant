"""Offline contract and Node.js unit tests for cloudflare/scheduler-worker."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKER_DIR = REPO_ROOT / "cloudflare" / "scheduler-worker"
WRANGLER_TOML = WORKER_DIR / "wrangler.toml"
WORKER_JS = WORKER_DIR / "src" / "index.js"


def test_cloudflare_worker_config_is_zero_secret_and_within_free_cron_limit() -> None:
    assert WRANGLER_TOML.exists(), "Missing cloudflare/scheduler-worker/wrangler.toml"
    assert WORKER_JS.exists(), "Missing cloudflare/scheduler-worker/src/index.js"

    toml_text = WRANGLER_TOML.read_text(encoding="utf-8")
    js_text = WORKER_JS.read_text(encoding="utf-8")

    # Must use only 1 cron trigger (Cloudflare Free plan allows max 5 account-wide)
    cron_block = re.search(r"crons\s*=\s*\[([^\]]+)\]", toml_text)
    assert cron_block is not None, "wrangler.toml must declare [triggers] crons"
    crons = re.findall(r'"([^"]+)"', cron_block.group(1))
    assert len(crons) == 1 and crons[0] == "*/5 * * * *"

    # Hard red line: ZERO secrets or personal emails in repo
    for forbidden in ("ghp_", "github_pat_", "MAIL_CODE", "@qq.com", "INITIAL_CAPITAL", "6400"):
        assert forbidden not in toml_text
        assert forbidden not in js_text
    assert re.search(r"^\s*GITHUB_TOKEN\s*=", toml_text, re.MULTILINE) is None

    # Syntax check with Node
    chk = subprocess.run(["node", "--check", str(WORKER_JS)], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, f"Node syntax check failed: {chk.stderr}"


def test_cloudflare_worker_schedule_mapping_retries_and_redaction() -> None:
    assert WORKER_JS.exists(), "Missing cloudflare/scheduler-worker/src/index.js"

    script = f"""
import assert from "node:assert/strict";
import worker, {{
  resolveDispatchesForUtcMs,
  triggerWorkflowDispatch,
}} from {json.dumps(WORKER_JS.resolve().as_uri())};

const bjUtcMs = (isoBj) => Date.parse(`${{isoBj}}+08:00`);

// 1. Verify ALL 7 weekday trading-day slots (Monday 2026-12-28)
const weekdayCases = [
  ["2026-12-28T08:25:00", "ashare_schedule.yml", {{ slot: "premarket" }}],
  ["2026-12-28T09:25:00", "ashare_schedule.yml", {{ slot: "auction" }}],
  ["2026-12-28T10:15:00", "ashare_schedule.yml", {{ slot: "news_refresh_intraday" }}],
  ["2026-12-28T11:35:00", "ashare_schedule.yml", {{ slot: "midday" }}],
  ["2026-12-28T13:30:00", "ashare_schedule.yml", {{ slot: "news_refresh_intraday" }}],
  ["2026-12-28T14:25:00", "ashare_schedule.yml", {{ slot: "close_decision" }}],
  ["2026-12-28T20:30:00", "ashare_schedule.yml", {{ slot: "afterhours" }}],
];
for (const [bj, wf, inputs] of weekdayCases) {{
  const got = resolveDispatchesForUtcMs(bjUtcMs(bj));
  assert.equal(got.length, 1, `Expected 1 dispatch for ${{bj}}, got ${{got.length}}`);
  assert.equal(got[0].workflow, wf);
  assert.deepEqual(got[0].inputs, inputs);
}}

// 2. Verify UTC midnight rollover: Sunday 2026-12-27 16:00 UTC == Monday 2026-12-28 00:00 BJ (no match)
assert.deepEqual(resolveDispatchesForUtcMs(Date.parse("2026-12-27T16:00:00Z")), []);
// Monday 00:25 UTC == Monday 08:25 BJ -> premarket
const monPremarket = resolveDispatchesForUtcMs(Date.parse("2026-12-28T00:25:00Z"));
assert.equal(monPremarket.length, 1);
assert.equal(monPremarket[0].inputs.slot, "premarket");

// 3. Verify Saturday & Sunday schedules including Sunday 20:00 weekend and 21:05 weekly backtest
const weekendCases = [
  ["2026-12-26T09:00:00", "ashare_schedule.yml", {{ slot: "news_refresh" }}],
  ["2026-12-26T13:00:00", "ashare_schedule.yml", {{ slot: "news_refresh" }}],
  ["2026-12-26T17:00:00", "ashare_schedule.yml", {{ slot: "news_refresh" }}],
  ["2026-12-26T21:00:00", "ashare_schedule.yml", {{ slot: "news_refresh" }}],
  ["2026-12-27T09:00:00", "ashare_schedule.yml", {{ slot: "news_refresh" }}],
  ["2026-12-27T13:00:00", "ashare_schedule.yml", {{ slot: "news_refresh" }}],
  ["2026-12-27T17:00:00", "ashare_schedule.yml", {{ slot: "news_refresh" }}],
  ["2026-12-27T20:00:00", "ashare_schedule.yml", {{ slot: "weekend" }}],
  ["2026-12-27T21:00:00", "ashare_schedule.yml", {{ slot: "news_refresh" }}],
  ["2026-12-27T21:05:00", "backtest_pack_weekly.yml", {{ incremental: "true" }}],
];
for (const [bj, wf, inputs] of weekendCases) {{
  const got = resolveDispatchesForUtcMs(bjUtcMs(bj));
  assert.equal(got.length, 1, `Expected 1 dispatch for ${{bj}}, got ${{got.length}}`);
  assert.equal(got[0].workflow, wf);
  assert.deepEqual(got[0].inputs, inputs);
}}

// 4. Non-scheduled times return empty array (including Sat 20:00 and Sat 21:05)
for (const bj of ["2026-12-26T20:00:00", "2026-12-26T21:05:00", "2026-12-28T09:55:00", "2026-12-28T14:30:00"]) {{
  assert.deepEqual(resolveDispatchesForUtcMs(bjUtcMs(bj)), [], `Expected 0 dispatches for ${{bj}}`);
}}

// 5. triggerWorkflowDispatch retries transient 502 and succeeds on 204
const calls = [];
let seq = 0;
const retryFetch = async (url, init) => {{
  seq += 1;
  calls.push({{ url, method: init.method, headers: init.headers, body: JSON.parse(init.body) }});
  if (seq === 1) {{
    return new Response("bad gateway", {{ status: 502 }});
  }}
  return new Response(null, {{ status: 204 }});
}};
const resOk = await triggerWorkflowDispatch(
  {{ workflow: "ashare_schedule.yml", inputs: {{ slot: "close_decision" }}, label: "14:25 尾盘决策" }},
  {{ GITHUB_OWNER: "lovins051120-hub", GITHUB_REPO: "ashare-cloud-assistant", GITHUB_REF: "main", GITHUB_TOKEN: "ghp_TEST_SECRET_999" }},
  {{ fetchFn: retryFetch, sleepFn: async () => {{}} }}
);
assert.equal(resOk.ok, true);
assert.equal(resOk.attempts, 2);
assert.equal(calls.length, 2);
assert.equal(calls[0].url, "https://api.github.com/repos/lovins051120-hub/ashare-cloud-assistant/actions/workflows/ashare_schedule.yml/dispatches");
assert.deepEqual(calls[0].body, {{ ref: "main", inputs: {{ slot: "close_decision" }} }});
assert.equal(calls[0].headers.Authorization, "Bearer ghp_TEST_SECRET_999");

// 6. 401 fails immediately without retry and NEVER leaks token in error string
let authCalls = 0;
const fail401Fetch = async () => {{
  authCalls += 1;
  return new Response("Bad credentials for ghp_TEST_SECRET_999", {{ status: 401 }});
}};
const res401 = await triggerWorkflowDispatch(
  {{ workflow: "ashare_schedule.yml", inputs: {{ slot: "midday" }}, label: "11:35 午间" }},
  {{ GITHUB_OWNER: "o", GITHUB_REPO: "r", GITHUB_REF: "main", GITHUB_TOKEN: "ghp_TEST_SECRET_999" }},
  {{ fetchFn: fail401Fetch, sleepFn: async () => {{}} }}
);
assert.equal(res401.ok, false);
assert.equal(authCalls, 1);
assert.equal(res401.status, 401);
assert.ok(!JSON.stringify(res401).includes("ghp_TEST_SECRET_999"));

// 7. Public HTTP fetch endpoint refuses triggers (404 scheduled-only)
const httpResp = await worker.fetch(new Request("https://example.workers.dev/"));
assert.equal(httpResp.status, 404);
console.log("WORKER_TESTS_OK");
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Worker JS tests failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "WORKER_TESTS_OK" in proc.stdout
