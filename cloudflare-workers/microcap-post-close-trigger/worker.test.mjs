import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("./worker.js", import.meta.url));
const { default: worker } = await import("data:text/javascript;base64," + source.toString("base64"));

const SUBA_PATH = "/repos/liuruojiang/multi-asset-allocation/actions/";
const SUBA_CRON = "30 9,10 * * MON-FRI";
const ASHARE_CRON = "30,50 9,10,12 * * MON-FRI";
const env = {
  GITHUB_TOKEN: "fixture-existing",
  ASHARE_GITHUB_TOKEN: "fixture-suba",
  SUBA_ENABLED: "true",
  PORTFOLIO_ENABLED: "true",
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

test("the second slot distinguishes sent mail, missing mail, and a failed archive readback", async (t) => {
  const requests = [];
  let sourceConclusion = "success";
  let receipt = true;
  t.mock.method(globalThis, "fetch", async (url, options) => {
    requests.push([options.method ?? "GET", new URL(url).pathname, options.body && JSON.parse(options.body).inputs]);
    if (options.method === "POST") return new Response(null, { status: 204 });
    const target = new URL(url);
    if (target.pathname.endsWith("/runs/47")) {
      return Response.json({ status: "completed", conclusion: sourceConclusion });
    }
    if (target.pathname.endsWith("/runs/48")) {
      return Response.json({ status: "completed", conclusion: "success", head_branch: "main",
        path: ".github/workflows/a-share-portfolio-close.yml",
        repository: { full_name: "liuruojiang/multi-asset-allocation" } });
    }
    if (!target.searchParams.has("name")) return Response.json({ artifacts: receipt ? [{
      name: "a-share-suba-2026-12-03-" + "a".repeat(40) + "-smtp-accepted", expired: false,
      workflow_run: { id: 48, head_branch: "main", repository_id: 9, head_repository_id: 9 },
    }] : [] });
    return Response.json({ total_count: 1, artifacts: [
      { name: "a-suba-close-2026-12-03", expired: false, workflow_run: { id: 47 } },
    ] });
  });
  await scheduled(SUBA_CRON, "2026-12-03T10:30:00Z");
  assert.deepEqual(requests.map(([method]) => method), ["GET", "GET", "GET", "GET"]);
  receipt = false;
  await scheduled(SUBA_CRON, "2026-12-03T10:30:00Z");
  assert.deepEqual(requests.at(-1), ["POST", SUBA_PATH + "workflows/a-share-portfolio-close.yml/dispatches",
    { date: "2026-12-03", deliver_suba: true }]);
  sourceConclusion = "failure";
  await scheduled(SUBA_CRON, "2026-12-03T10:30:00Z");
  assert.deepEqual(requests.at(-1), ["POST", SUBA_PATH + "workflows/a-share-suba-close.yml/dispatches",
    { validation_only: false, recover_current_session: "2026-12-03" }]);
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

test("the A-share cron dispatches only the intended Sub-A and portfolio slots", async (t) => {
  const posts = [];
  t.mock.method(globalThis, "fetch", async (target, options) => {
    if (options.method !== "POST") return Response.json({ artifacts: [], total_count: 0 });
    assert.equal(options.headers.Authorization, "Bearer fixture-suba");
    posts.push([new URL(target).pathname, JSON.parse(options.body).inputs]);
    return new Response(null, { status: 204 });
  });
  for (const time of ["09:30", "09:50", "10:30", "10:50", "12:30", "12:50"]) {
    await scheduled(ASHARE_CRON, `2026-12-03T${time}:00Z`);
  }
  await scheduled(ASHARE_CRON, "2026-12-03T12:30:00Z", { ...env, PORTFOLIO_ENABLED: "false" });
  const suba = [SUBA_PATH + "workflows/a-share-suba-close.yml/dispatches",
    { validation_only: false, recover_current_session: "2026-12-03" }];
  const portfolio = [SUBA_PATH + "workflows/a-share-portfolio-close.yml/dispatches",
    { date: "2026-12-03", deliver_portfolio: true }];
  assert.deepEqual(posts, [suba, suba, portfolio, portfolio]);
});

test("an ambiguous portfolio dispatch accepts only the same dated workflow slot", async (t) => {
  let posts = 0;
  t.mock.method(globalThis, "fetch", async (target, options) => {
    const url = new URL(target);
    assert.ok(url.pathname.startsWith(SUBA_PATH + "workflows/a-share-portfolio-close.yml/"));
    if (options.method === "POST") {
      posts += 1;
      return new Response(null, { status: 503 });
    }
    assert.equal(url.searchParams.get("created"), ">=2026-12-03T12:49:00.000Z");
    return Response.json({ workflow_runs: [{
      display_title: "A-share portfolio delivery 2026-12-03",
      event: "workflow_dispatch", head_branch: "main", created_at: "2026-12-03T12:50:03Z",
      path: ".github/workflows/a-share-portfolio-close.yml",
      repository: { full_name: "liuruojiang/multi-asset-allocation" },
    }] });
  });
  await scheduled(ASHARE_CRON, "2026-12-03T12:50:00Z");
  assert.equal(posts, 1);
});
