// Zero-cost Cloudflare Workers external Cron dispatcher for A-share Cloud Assistant.
//
// Replaces unreliable best-effort GitHub Actions `on: schedule` queues by firing
// authenticated GitHub `workflow_dispatch` events strictly on Beijing time (UTC+8).
// Uses a single 5-minute Cron Trigger (`*/5 * * * *`, 1 of 5 allowed on Cloudflare Free plan).

const BJ_OFFSET_MS = 8 * 60 * 60 * 1000;
const MAX_ATTEMPTS = 3;

export const SCHEDULE_RULES = Object.freeze([
  // Mon-Fri (Asia/Shanghai): 7 intraday / EOD / news slots
  Object.freeze({ days: [1, 2, 3, 4, 5], hhmm: "08:25", workflow: "ashare_schedule.yml", inputs: { slot: "premarket" }, label: "08:25 盘前准备" }),
  Object.freeze({ days: [1, 2, 3, 4, 5], hhmm: "09:25", workflow: "ashare_schedule.yml", inputs: { slot: "auction" }, label: "09:25 竞价观察" }),
  Object.freeze({ days: [1, 2, 3, 4, 5], hhmm: "10:15", workflow: "ashare_schedule.yml", inputs: { slot: "news_refresh_intraday" }, label: "10:15 早盘快讯" }),
  Object.freeze({ days: [1, 2, 3, 4, 5], hhmm: "11:35", workflow: "ashare_schedule.yml", inputs: { slot: "midday" }, label: "11:35 午间复盘" }),
  Object.freeze({ days: [1, 2, 3, 4, 5], hhmm: "13:30", workflow: "ashare_schedule.yml", inputs: { slot: "news_refresh_intraday" }, label: "13:30 午后快讯" }),
  Object.freeze({ days: [1, 2, 3, 4, 5], hhmm: "14:25", workflow: "ashare_schedule.yml", inputs: { slot: "close_decision" }, label: "14:25 尾盘决策" }),
  Object.freeze({ days: [1, 2, 3, 4, 5], hhmm: "20:30", workflow: "ashare_schedule.yml", inputs: { slot: "afterhours" }, label: "20:30 收盘总结" }),

  // Sunday 20:00 BJ: weekend briefing; Sunday 21:05 BJ: weekly backtest shards (staggered +5m from 21:00 news)
  Object.freeze({ days: [0], hhmm: "20:00", workflow: "ashare_schedule.yml", inputs: { slot: "weekend" }, label: "周日 20:00 要闻" }),
  Object.freeze({ days: [0], hhmm: "21:05", workflow: "backtest_pack_weekly.yml", inputs: { incremental: "true" }, label: "周日 21:05 回测月度分片" }),

  // Sat & Sun: 4x/day quant news refresh
  Object.freeze({ days: [0, 6], hhmm: "09:00", workflow: "ashare_schedule.yml", inputs: { slot: "news_refresh" }, label: "周末 09:00 快讯" }),
  Object.freeze({ days: [0, 6], hhmm: "13:00", workflow: "ashare_schedule.yml", inputs: { slot: "news_refresh" }, label: "周末 13:00 快讯" }),
  Object.freeze({ days: [0, 6], hhmm: "17:00", workflow: "ashare_schedule.yml", inputs: { slot: "news_refresh" }, label: "周末 17:00 快讯" }),
  Object.freeze({ days: [0, 6], hhmm: "21:00", workflow: "ashare_schedule.yml", inputs: { slot: "news_refresh" }, label: "周末 21:00 快讯" }),
]);

function pad2(n) {
  return String(n).padStart(2, "0");
}

function redactSecret(text, secret) {
  const s = String(text ?? "");
  if (!secret) return s;
  return s.split(secret).join("[REDACTED]");
}

export function toBeijingParts(utcMs) {
  const ts = Number(utcMs);
  const bj = new Date(ts + BJ_OFFSET_MS);
  const year = bj.getUTCFullYear();
  const month = bj.getUTCMonth() + 1;
  const day = bj.getUTCDate();
  const dayOfWeek = bj.getUTCDay(); // 0=Sun .. 6=Sat
  const hour = bj.getUTCHours();
  const minute = bj.getUTCMinutes();
  const hhmm = `${pad2(hour)}:${pad2(minute)}`;
  const isoBj = `${year}-${pad2(month)}-${pad2(day)} ${hhmm}:00`;
  return { year, month, day, dayOfWeek, hour, minute, hhmm, isoBj };
}

export function resolveDispatchesForUtcMs(utcMs) {
  const parts = toBeijingParts(utcMs);
  const matches = [];
  for (const rule of SCHEDULE_RULES) {
    if (rule.days.includes(parts.dayOfWeek) && rule.hhmm === parts.hhmm) {
      matches.push({
        workflow: rule.workflow,
        inputs: { ...rule.inputs },
        label: rule.label,
        bjTime: parts.isoBj,
      });
    }
  }
  return matches;
}

function defaultSleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function triggerWorkflowDispatch(
  dispatch,
  env,
  { fetchFn = fetch, sleepFn = defaultSleep } = {}
) {
  const token = String(env?.GITHUB_TOKEN ?? "").trim();
  const owner = String(env?.GITHUB_OWNER ?? "").trim();
  const repo = String(env?.GITHUB_REPO ?? "").trim();
  const ref = String(env?.GITHUB_REF ?? "main").trim() || "main";

  if (!token || !owner || !repo) {
    return {
      ok: false,
      status: 0,
      attempts: 0,
      workflow: dispatch.workflow,
      inputs: dispatch.inputs,
      error: "Missing required env: GITHUB_TOKEN, GITHUB_OWNER, or GITHUB_REPO",
    };
  }

  const url = `https://api.github.com/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/actions/workflows/${encodeURIComponent(dispatch.workflow)}/dispatches`;
  const headers = {
    Accept: "application/vnd.github+json",
    Authorization: `Bearer ${token}`,
    "Content-Type": "application/json",
    "User-Agent": "ashare-cloud-scheduler/1.0",
    "X-GitHub-Api-Version": "2022-11-28",
  };
  const body = JSON.stringify({ ref, inputs: dispatch.inputs });
  const timeoutMs = 10000;

  let lastStatus = 0;
  let lastError = "";
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    try {
      const reqInit = { method: "POST", headers, body };
      if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
        reqInit.signal = AbortSignal.timeout(timeoutMs);
      }
      const resp = await fetchFn(url, reqInit);
      lastStatus = Number(resp.status || 0);
      if (lastStatus >= 200 && lastStatus < 300) {
        await resp.body?.cancel?.().catch(() => {});
        return {
          ok: true,
          status: lastStatus,
          attempts: attempt,
          workflow: dispatch.workflow,
          inputs: dispatch.inputs,
        };
      }
      const rawBody = await resp.text().catch(() => "");
      lastError = redactSecret(`HTTP ${lastStatus}: ${rawBody.slice(0, 200)}`, token);
      const retryable = lastStatus === 429 || lastStatus >= 500;
      if (!retryable || attempt === MAX_ATTEMPTS) {
        return {
          ok: false,
          status: lastStatus,
          attempts: attempt,
          workflow: dispatch.workflow,
          inputs: dispatch.inputs,
          error: lastError,
        };
      }
    } catch (err) {
      lastError = redactSecret(err?.message || String(err), token);
      if (attempt === MAX_ATTEMPTS) {
        return {
          ok: false,
          status: 0,
          attempts: attempt,
          workflow: dispatch.workflow,
          inputs: dispatch.inputs,
          error: lastError,
        };
      }
    }
    await sleepFn(500 * attempt);
  }

  return {
    ok: false,
    status: lastStatus,
    attempts: MAX_ATTEMPTS,
    workflow: dispatch.workflow,
    inputs: dispatch.inputs,
    error: lastError || "Unknown dispatch error",
  };
}

export default {
  async scheduled(event, env) {
    const scheduledMs = Number(event?.scheduledTime ?? Date.now());
    const dispatches = resolveDispatchesForUtcMs(scheduledMs);
    if (dispatches.length === 0) {
      return;
    }

    const failures = [];
    for (const item of dispatches) {
      const res = await triggerWorkflowDispatch(item, env);
      if (res.ok) {
        console.log(
          JSON.stringify({
            event: "dispatch_ok",
            bjTime: item.bjTime,
            label: item.label,
            workflow: res.workflow,
            inputs: res.inputs,
            status: res.status,
            attempts: res.attempts,
          })
        );
      } else {
        console.error(
          JSON.stringify({
            event: "dispatch_failed",
            bjTime: item.bjTime,
            label: item.label,
            workflow: res.workflow,
            inputs: res.inputs,
            status: res.status,
            attempts: res.attempts,
            error: res.error,
          })
        );
        failures.push(`${item.label}(${res.workflow}): ${res.error}`);
      }
    }

    if (failures.length > 0) {
      throw new Error(`Dispatch failed: ${failures.join("; ")}`);
    }
  },

  async fetch() {
    return new Response(
      JSON.stringify({ ok: false, error: "scheduled-only worker" }),
      {
        status: 404,
        headers: { "Content-Type": "application/json; charset=utf-8" },
      }
    );
  },
};
