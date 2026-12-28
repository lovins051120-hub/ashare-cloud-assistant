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

// 7. 429 rate-limit retries and succeeds on 204
let rlCalls = 0;
const rlFetch = async () => {{
  rlCalls += 1;
  return rlCalls === 1 ? new Response("rate limited", {{ status: 429 }}) : new Response(null, {{ status: 204 }});
}};
const res429 = await triggerWorkflowDispatch(
  {{ workflow: "ashare_schedule.yml", inputs: {{ slot: "premarket" }}, label: "08:25" }},
  {{ GITHUB_OWNER: "o", GITHUB_REPO: "r", GITHUB_REF: "main", GITHUB_TOKEN: "ghp_RL_SECRET" }},
  {{ fetchFn: rlFetch, sleepFn: async () => {{}} }}
);
assert.equal(res429.ok, true);
assert.equal(res429.attempts, 2);

// 8. Network error retries up to 3 attempts and redacts token in thrown error message
let netCalls = 0;
const netFailFetch = async () => {{
  netCalls += 1;
  throw new Error("network boom ghp_NET_SECRET");
}};
const resNet = await triggerWorkflowDispatch(
  {{ workflow: "ashare_schedule.yml", inputs: {{ slot: "auction" }}, label: "09:25" }},
  {{ GITHUB_OWNER: "o", GITHUB_REPO: "r", GITHUB_REF: "main", GITHUB_TOKEN: "ghp_NET_SECRET" }},
  {{ fetchFn: netFailFetch, sleepFn: async () => {{}} }}
);
assert.equal(resNet.ok, false);
assert.equal(resNet.attempts, 3);
assert.equal(netCalls, 3);
assert.ok(!JSON.stringify(resNet).includes("ghp_NET_SECRET"));
assert.ok(resNet.error.includes("[REDACTED]"));

// 9. Missing env fails immediately without calling fetch
let missingCalls = 0;
const resMissing = await triggerWorkflowDispatch(
  {{ workflow: "ashare_schedule.yml", inputs: {{ slot: "midday" }}, label: "11:35" }},
  {{ GITHUB_OWNER: "o", GITHUB_REPO: "r" }},
  {{ fetchFn: async () => {{ missingCalls += 1; return new Response(null, {{ status: 204 }}); }} }}
);
assert.equal(resMissing.ok, false);
assert.equal(resMissing.attempts, 0);
assert.equal(missingCalls, 0);

// 10. End-to-end worker.scheduled(): no-op tick, success tick, and thrown error on failed dispatch
const origFetch = globalThis.fetch;
try {{
  let scheduledCalls = [];
  globalThis.fetch = async (url, init) => {{
    scheduledCalls.push({{ url, body: JSON.parse(init.body) }});
    return new Response(null, {{ status: 204 }});
  }};
  // Non-matching minute -> 0 fetches
  await worker.scheduled({{ scheduledTime: bjUtcMs("2026-12-28T09:55:00") }}, {{ GITHUB_OWNER: "o", GITHUB_REPO: "r", GITHUB_TOKEN: "t" }});
  assert.equal(scheduledCalls.length, 0);
  // Matching 14:25 Mon -> 1 fetch for close_decision
  await worker.scheduled({{ scheduledTime: bjUtcMs("2026-12-28T14:25:00") }}, {{ GITHUB_OWNER: "o", GITHUB_REPO: "r", GITHUB_TOKEN: "t" }});
  assert.equal(scheduledCalls.length, 1);
  assert.deepEqual(scheduledCalls[0].body, {{ ref: "main", inputs: {{ slot: "close_decision" }} }});
  // Failed dispatch -> scheduled() rejects so Cloudflare records failure
  globalThis.fetch = async () => new Response("forbidden", {{ status: 403 }});
  await assert.rejects(
    () => worker.scheduled({{ scheduledTime: bjUtcMs("2026-12-28T14:25:00") }}, {{ GITHUB_OWNER: "o", GITHUB_REPO: "r", GITHUB_TOKEN: "t" }}),
    /Dispatch failed/
  );
}} finally {{
  globalThis.fetch = origFetch;
}}

// 11. Public HTTP fetch endpoint refuses triggers (404 scheduled-only)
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


def test_cloudflare_worker_matches_github_workflow_schedule_slots() -> None:
    wf_text = (REPO_ROOT / ".github" / "workflows" / "ashare_schedule.yml").read_text(encoding="utf-8")
    js_text = WORKER_JS.read_text(encoding="utf-8")
    for slot in ("premarket", "auction", "news_refresh_intraday", "midday", "close_decision", "afterhours", "weekend", "news_refresh"):
        assert f'SLOT="{slot}"' in wf_text or f"- {slot}" in wf_text
        assert f'slot: "{slot}"' in js_text
    assert 'workflow: "backtest_pack_weekly.yml"' in js_text
