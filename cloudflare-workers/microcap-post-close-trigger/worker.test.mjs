import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("./worker.js", import.meta.url));
const { default: worker } = await import("data:text/javascript;base64," + source.toString("base64"));

const SUBA_PATH = "/repos/liuruojiang/multi-asset-allocation/actions/";
const SUBA_CRON = "30 9,10 * * MON-FRI";
const env = {
  GITHUB_TOKEN: "fixture-existing",
  ASHARE_GITHUB_TOKEN: "fixture-suba",
  SUBA_ENABLED: "true",
  MEMBER_DAILY_ENABLED: "true",
};

async function scheduled(cron, scheduledTime, bindings = env) {
  const pending = [];
  await worker.scheduled({ cron, scheduledTime: Date.parse(scheduledTime) }, bindings, {
    waitUntil(promise) { pending.push(promise); },
  });
  return Promise.all(pending);
}

test("Sub-A uses its own repository and token with only today's admission inputs", async (t) => {
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    requests.push({ path: new URL(url).pathname, options });
    return options.method === "POST" ? new Response(null, { status: 204 })
      : Response.json({ artifacts: [], total_count: 0 });
  });
  await scheduled(SUBA_CRON, "2026-12-03T09:30:00Z");
  assert.equal(requests.length, 2);
  assert.ok(requests.every(({ path, options }) => path.startsWith(SUBA_PATH)
    && options.headers.Authorization === "Bearer fixture-suba"));
  assert.deepEqual(JSON.parse(requests[1].options.body), {
    ref: "main", inputs: { validation_only: false, recover_current_session: "2026-12-03" },
  });
  await assert.rejects(scheduled(SUBA_CRON, "2026-12-03T09:30:00Z", {
    ...env, ASHARE_GITHUB_TOKEN: undefined,
  }), /Missing ASHARE_GITHUB_TOKEN/);
  assert.equal(requests.length, 2);
});

test("the second slot skips a successful archive and preserves recovery of a failed readback", async (t) => {
  const methods = [];
  let sourceConclusion = "success";
  t.mock.method(globalThis, "fetch", async (url, options) => {
    methods.push(options.method ?? "GET");
    if (options.method === "POST") return new Response(null, { status: 204 });
    if (new URL(url).pathname.endsWith("/runs/47")) {
      return Response.json({ status: "completed", conclusion: sourceConclusion });
    }
    return Response.json({ total_count: 1, artifacts: [
      { name: "a-suba-close-2026-12-03", expired: false, workflow_run: { id: 47 } },
    ] });
  });
  await scheduled(SUBA_CRON, "2026-12-03T10:30:00Z");
  assert.deepEqual(methods, ["GET", "GET"]);
  sourceConclusion = "failure";
  await scheduled(SUBA_CRON, "2026-12-03T10:30:00Z");
  assert.deepEqual(methods.slice(2), ["GET", "GET", "POST"]);
});

test("an ambiguous Sub-A POST is reconciled by exact dated title and slot", async (t) => {
  let posts = 0;
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const { pathname } = new URL(url);
    if (options.method === "POST") {
      posts += 1;
      return new Response(null, { status: 503 });
    }
    if (pathname.endsWith("/artifacts")) return Response.json({ artifacts: [], total_count: 0 });
    return Response.json({ workflow_runs: [{
      display_title: "Sub-A same-session recovery 2026-12-03",
      event: "workflow_dispatch", head_branch: "main", created_at: "2026-12-03T10:30:03Z",
      path: ".github/workflows/a-share-suba-close.yml",
      repository: { full_name: "liuruojiang/multi-asset-allocation" },
    }] });
  });
  await scheduled(SUBA_CRON, "2026-12-03T10:30:00Z");
  assert.equal(posts, 1);
});

test("the grouped cron keeps Microcap and IC/IM on their original repository and slots", async (t) => {
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    requests.push([new URL(url).pathname, options.headers.Authorization]);
    return new Response(null, { status: 204 });
  });
  const grouped = "0 8,12 * * MON-FRI";
  await scheduled(grouped, "2026-12-03T08:00:00Z");
  await scheduled(grouped, "2026-12-03T12:00:00Z");
  await scheduled("0 8 * * MON-FRI", "2026-12-03T08:00:00Z");
  await scheduled("0 12 * * MON-FRI", "2026-12-03T12:00:00Z");
  const base = "/repos/liuruojiang/codex-daily-automation-probe/actions/workflows/";
  assert.deepEqual(requests, [
    [base + "microcap-member-daily.yml/dispatches", "Bearer fixture-existing"],
    [base + "ic-im-v1-4-daily-digest.yml/dispatches", "Bearer fixture-existing"],
    [base + "microcap-member-daily.yml/dispatches", "Bearer fixture-existing"],
    [base + "ic-im-v1-4-daily-digest.yml/dispatches", "Bearer fixture-existing"],
  ]);
});
