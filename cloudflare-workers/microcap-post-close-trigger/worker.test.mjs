import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("./worker.js", import.meta.url));
const { default: worker, dispatchLeguleguDaily, requireLeguleguDailyReceipt, dispatchQuantCloudSlot, quantCloudSlot, quantCloudRequests, icimPreopenSlot, dispatchIcimPreopen, quantReadOnlyRepairSlot, repairQuantReadOnly, reconcileCloudRepairs, quantCutoverAuditSlot, runQuantCutoverAudit } = await import("data:text/javascript;base64," + source.toString("base64"));

const SUBA_PATH = "/repos/liuruojiang/multi-asset-allocation/actions/";
const SUBA_CRON = "30 9,10 * * MON-FRI";
const ASHARE_CRON = "30,50 9,10,11,12,13 * * MON-FRI";
const REBALANCE_AND_LATE_PORTFOLIO_CRON = "10 7,14 * * MON-FRI";
const PREVIOUS_ASHARE_CRON = "30,50 9,10,12 * * MON-FRI";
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
  for (const time of ["09:30", "09:50", "10:30", "10:50", "12:30", "12:50", "13:30", "13:50"]) {
    await scheduled(ASHARE_CRON, `2026-12-03T${time}:00Z`);
  }
  await scheduled(REBALANCE_AND_LATE_PORTFOLIO_CRON, "2026-12-03T14:10:00Z");
  await scheduled(REBALANCE_AND_LATE_PORTFOLIO_CRON, "2026-12-03T14:10:00Z",
    { ...env, PORTFOLIO_ENABLED: "false" });
  await scheduled(ASHARE_CRON, "2026-12-03T12:30:00Z", { ...env, PORTFOLIO_ENABLED: "false" });
  const suba = [SUBA_PATH + "workflows/a-share-suba-close.yml/dispatches",
    { validation_only: false, recover_current_session: "2026-12-03" }];
  const portfolio = [SUBA_PATH + "workflows/a-share-portfolio-close.yml/dispatches",
    { date: "2026-12-03", deliver_portfolio: true }];
  assert.deepEqual(posts, [suba, suba, portfolio, portfolio, portfolio, portfolio]);
});

test("grouped 15:10 rebalance keeps the original member owner and route", async (t) => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (target, options) => {
    calls.push([new URL(target).pathname, options.headers.Authorization, JSON.parse(options.body).inputs]);
    return new Response(null, { status: 204 });
  });
  await scheduled(REBALANCE_AND_LATE_PORTFOLIO_CRON, "2026-12-03T07:10:00Z");
  assert.deepEqual(calls, [[
    "/repos/liuruojiang/codex-daily-automation-probe/actions/workflows/microcap-member-maintenance.yml/dispatches",
    "Bearer fixture-existing", { task: "rebalance", dispatch_key: "microcap-rebalance-20261203T071000000Z" },
  ]]);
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


test("the valuation cron is disabled until activation and creates one Workflow identity per slot", async () => {
  const slot = Date.parse("2026-12-08T11:30:00Z");
  const controller = { cron: ASHARE_CRON, scheduledTime: slot };
  const calls = [];
  const pending = [];
  const ctx = { waitUntil: (work) => pending.push(work) };
  let created = false;
  const binding = {
    async create(options) {
      calls.push(options);
      if (created) throw new Error("already exists");
      created = true;
    },
    async get(id) {
      assert.equal(id, "icim-legulegu-valuation-2026-12-08");
      return { async status() { return { status: "running" }; } };
    },
  };
  await worker.scheduled(controller, { ICIM_LEGULEGU_DAILY: binding }, ctx);
  assert.equal(calls.length, 0);
  const env = { ICIM_LEGULEGU_DAILY: binding, ICIM_LEGULEGU_DAILY_ENABLED: "true" };
  await worker.scheduled({ ...controller, cron: PREVIOUS_ASHARE_CRON }, env, ctx);
  await worker.scheduled({ ...controller, scheduledTime: slot + 20 * 60_000 }, env, ctx);
  assert.equal(calls.length, 0);
  // Match the first live trigger, which arrived seven seconds into the cron minute.
  await worker.scheduled({ ...controller, scheduledTime: slot + 7_000 }, env, ctx);
  await Promise.all(pending);
  await worker.scheduled({ ...controller,
    cron: "30,40,50 9,10,11,12,13 * * MON-FRI", scheduledTime: slot + 10 * 60_000 }, env, ctx);
  await Promise.all(pending);
  assert.deepEqual(calls, [
    { id: "icim-legulegu-valuation-2026-12-08", params: { scheduledTime: slot } },
    { id: "icim-legulegu-valuation-2026-12-08", params: { scheduledTime: slot } },
  ]);
  assert.equal(created, true);
});

test("daily valuation dispatch binds date and run ID and rejects the deadline", async (t) => {
  const slot = Date.parse("2026-12-08T11:30:00Z");
  const release = "2026-12-08T11:30:00.328Z";
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, request) => {
    requests.push({ url, request });
    return Response.json({ workflow_run_id: 81234 });
  });
  const env = { GITHUB_TOKEN: "test-only" };
  const accepted = await dispatchLeguleguDaily(env, slot, release);
  assert.deepEqual(accepted, { github_run_id: 81234, acceptance: "response" });
  assert.match(requests[0].url, /\/icim-legulegu-daily\.yml\/dispatches$/);
  assert.deepEqual(JSON.parse(requests[0].request.body), {
    ref: "main",
    inputs: { mode: "scheduled", expected_date: "2026-12-08",
      triggered_at: release, dispatch_key: "scheduled-2026-12-08" },
  });
  await assert.rejects(dispatchLeguleguDaily(env, slot, "2026-12-08T11:50:00.000Z"), /outside/);
  assert.equal(requests.length, 1);
});

test("a failed or paused dated valuation instance is not acknowledged as healthy", async () => {
  for (const status of ["paused", "errored", "terminated", "unknown"]) {
    let creations = 0;
    const bindings = {
      ICIM_LEGULEGU_DAILY_ENABLED: "true",
      ICIM_LEGULEGU_DAILY: {
        async create() {
          creations += 1;
          throw new Error("already exists");
        },
        async get() {
          return { async status() { return { status }; } };
        },
      },
    };
    await assert.rejects(scheduled(ASHARE_CRON, "2026-12-08T11:30:00Z", bindings),
      new RegExp("has status " + status));
    assert.equal(creations, 1);
  }
});

test("production dispatch reports accepted without a run only as an unresolved failure", async (t) => {
  const methods = [];
  t.mock.method(globalThis, "fetch", async (_url, options) => {
    methods.push(options.method ?? "GET");
    return options.method === "POST" ? new Response(null, { status: 204 })
      : Response.json({ total_count: 0, workflow_runs: [] });
  });
  const slot = Date.parse("2026-12-08T11:30:00Z");
  await assert.rejects(dispatchLeguleguDaily(env, slot, "2026-12-08T11:30:00.328Z"), /no confirmed GitHub run/);
  assert.deepEqual(methods, ["POST", "GET", "GET", "GET"]);
});

test("receipt handoff requires exact run identity and exactly one active artifact", async (t) => {
  const date = "2026-12-08";
  const released = date + "T11:30:00.328Z";
  const run = {
    id: 456, head_branch: "main", event: "workflow_dispatch", run_attempt: 1, created_at: date + "T11:30:00Z",
    repository: { full_name: "liuruojiang/codex-daily-automation-probe" },
    path: ".github/workflows/icim-legulegu-daily.yml",
    display_title: "icim-legulegu-daily:scheduled-" + date + ":" + released,
    status: "completed", conclusion: "success",
  };
  const artifact = { id: 457, name: "icim-legulegu-publication-" + date, expired: false, size_in_bytes: 191 };
  let rows = [artifact];
  const reads = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    reads.push(options.method ?? "GET");
    if (url.includes("/artifacts")) return Response.json({ total_count: rows.length, artifacts: rows });
    return Response.json(run);
  });
  assert.equal(await requireLeguleguDailyReceipt(env, 456, date, released), 457);
  rows = [];
  await assert.rejects(requireLeguleguDailyReceipt(env, 456, date, released), /no unique active/);
  rows = [artifact, artifact];
  await assert.rejects(requireLeguleguDailyReceipt(env, 456, date, released), /no unique active/);
  run.conclusion = "failure";
  await assert.rejects(requireLeguleguDailyReceipt(env, 456, date, released), /did not complete/);
  run.conclusion = "success";
  run.created_at = date + "T11:50:00Z";
  await assert.rejects(requireLeguleguDailyReceipt(env, 456, date, released), /did not complete/);
  run.created_at = date + "T11:30:00Z";
  run.display_title = "wrong";
  await assert.rejects(requireLeguleguDailyReceipt(env, 456, date, released), /did not complete/);
  assert.ok(reads.every((method) => method === "GET"));
});

test("the new clock reserves one durable slot and leaves disabled production paths idle", async () => {
  const cron = "0,5,10,15,20,25,40,45,55 1,2,3,6,7,12,13,14 * * MON-FRI";
  const calls = [];
  const active = { ...env, ICIM_CLOUD_PREPARE_ENABLED: "true", QUANT_CLOUD_SLOT: {
    async create({ id }) {
      calls.push(id);
      if (calls.length > 1) throw new Error("existing instance");
    },
    async get(id) {
      assert.equal(id, "quant-cloud-prepare-2026-12-09");
      return { status: async () => ({ status: "running" }) };
    },
  } };
  const morning = "2026-12-09T02:00:00Z";
  await scheduled(cron, morning, env);
  assert.deepEqual(calls, []);
  await scheduled(cron, "2026-12-09T02:10:00Z", active);
  assert.deepEqual(calls, []);
  await scheduled(cron, morning, active);
  await scheduled(cron, "2026-12-09T02:05:00Z", active);
  assert.deepEqual(new Set(calls), new Set(["quant-cloud-prepare-2026-12-09"]));
  assert.equal(quantCloudSlot(Date.parse("2026-12-12T02:00:00Z")), null);
  assert.equal(quantCloudRequests("prepare", active).length, 1);
});

test("cloud readback uses the original private workflow without sending or recomputing", async (t) => {
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    requests.push({ path: new URL(url).pathname, token: options.headers.Authorization,
      body: JSON.parse(options.body) });
    return new Response(null, { status: 204 });
  });
  const bindings = { ...env, MICROCAP_CLOUD_CLOSEOUT_ENABLED: "true" };
  const stamp = Date.parse("2026-12-09T03:00:00Z");
  const [[workflow, inputs]] = quantCloudRequests("1100", bindings);
  await dispatchQuantCloudSlot(bindings, workflow, inputs, stamp);
  assert.deepEqual(requests, [{
    path: SUBA_PATH + "workflows/a-share-portfolio-close.yml/dispatches",
    token: "Bearer fixture-suba",
    body: { ref: "main", inputs: { date: "2026-12-09", readback_closeout: true, readback_slot: "1100" } },
  }]);
});

test("the 09:00 owner flag selects one source route at the existing clock", async (t) => {
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    requests.push([new URL(url).pathname, JSON.parse(options.body)]);
    return new Response(null, { status: 204 });
  });
  const clock = "2026-12-09T01:00:00Z";
  await scheduled("0 1 * * *", clock);
  assert.equal(requests.filter(([path]) => path.endsWith("microcap-member-maintenance.yml/dispatches")).length, 1);
  const reserved = [];
  requests.length = 0;
  await scheduled("0 1 * * *", clock, { ...env, MICROCAP_CLOUD_SOURCE_ENABLED: "true",
    QUANT_CLOUD_SLOT: { async create({ id }) { reserved.push(id); } } });
  assert.deepEqual(reserved, ["quant-cloud-source_prepare-2026-12-09"]);
  assert.equal(requests.filter(([path]) => path.endsWith("microcap-member-maintenance.yml/dispatches")).length, 0);
});

test("the combined cron retains the two replaced legacy production times", async (t) => {
  const paths = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    paths.push(new URL(url).pathname);
    return new Response(null, { status: 204 });
  });
  const cron = "0,5,10,15,20,25,40,45,55 1,2,3,6,7,12,13,14 * * MON-FRI";
  await scheduled(cron, "2026-12-09T07:10:00Z");
  await scheduled(cron, "2026-12-09T14:10:00Z");
  assert.deepEqual(paths, [
    "/repos/liuruojiang/codex-daily-automation-probe/actions/workflows/microcap-member-maintenance.yml/dispatches",
    SUBA_PATH + "workflows/a-share-portfolio-close.yml/dispatches",
  ]);
});

test("the local owner keeps Cloudflare from submitting an extra IC/IM preopen run", async (t) => {
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    requests.push([url, options.method]);
    return new Response(null, { status: 204 });
  });
  await scheduled("0 1 * * *", "2026-12-09T01:00:07Z", {
    ...env, MEMBER_DAILY_ENABLED: "false", ICIM_PREOPEN_ENABLED: "true", ICIM_PREOPEN_OWNER: "local",
  });
  assert.equal(requests.length, 1);
  assert.match(requests[0][0], /ai-hot-digest/);
});

test("cloud preopen triggers share one durable identity across sources and retries", async (t) => {
  const calls = [], ticks = "0,5,10,15,20,25,40,45,55 1,2,3,6,7,12,13,14 * * MON-FRI";
  t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 204 }));
  const bindings = { ...env, MEMBER_DAILY_ENABLED: "false",
    ICIM_PREOPEN_ENABLED: "true", ICIM_PREOPEN_OWNER: "cloud",
    QUANT_CLOUD_SLOT: {
      async create(value) {
        calls.push(value);
        if (calls.length > 1) throw new Error("instance exists");
      },
      async get(id) {
        assert.equal(id, "icim-preopen-2026-12-09");
        return { async status() { return { status: "running" }; } };
      },
    },
  };
  await scheduled("0 1 * * *", "2026-12-09T01:00:07Z", bindings);
  for (const minute of ["00", "05", "20"]) {
    await scheduled(ticks, "2026-12-09T01:" + minute + ":13Z", bindings);
  }
  assert.deepEqual(calls, Array(4).fill({
    id: "icim-preopen-2026-12-09", params: { scheduledTime: Date.parse("2026-12-09T01:00:00Z") },
  }));
});

test("retired preopen cannot create a slot or dispatch on either clock, including stale flags", async (t) => {
  const config = JSON.parse(await readFile(new URL("./wrangler.jsonc", import.meta.url), "utf8"));
  assert.equal(config.vars.ICIM_PREOPEN_ENABLED, "false");
  assert.equal(config.vars.ICIM_LEGULEGU_DAILY_ENABLED, "true");
  const calls = [], slots = [];
  t.mock.method(globalThis, "fetch", async url => {
    calls.push(String(url));
    return new Response(null, {status:204});
  });
  for (const day of ["2026-12-21", "2026-12-22", "2027-01-04"]) {
    for (const owner of ["cloud", undefined]) {
      const bindings = {...env, MEMBER_DAILY_ENABLED:"false", ICIM_PREOPEN_ENABLED:"true",
        ICIM_PREOPEN_OWNER:owner, QUANT_CLOUD_SLOT:{async create(slot){slots.push(slot.id);}}};
      await scheduled("0 1 * * *", day+"T01:00:08Z", bindings);
      for (const mm of ["00","05","20"]) {
        const stamp = day+"T01:"+mm+":13Z";
        assert.equal(icimPreopenSlot(Date.parse(stamp)), null);
        await scheduled("0,5,10,15,20,25,40,45,55 1,2,3,6,7,12,13,14 * * MON-FRI", stamp, bindings);
      }
    }
  }
  assert.equal(calls.filter(url=>url.includes("ai-hot-digest.yml")).length, 6);
  assert.deepEqual(calls.filter(url=>url.includes("ic-im-v1-4")), []);
  assert.deepEqual(slots.filter(id=>id.startsWith("icim-preopen-")), []);
  const stamp=Date.parse("2026-12-21T01:00:00Z");
  await assert.rejects(dispatchIcimPreopen({...env,ICIM_PREOPEN_OWNER:"cloud"},
    {scheduledTime:stamp,id:"icim-preopen-2026-12-21"}, stamp),/window/);
});

test("preopen attaches to the exact run and fails closed on ambiguous or incomplete reads", async (t) => {
  const slot = icimPreopenSlot(Date.parse("2026-12-09T01:00:07Z"));
  const bindings = { ...env, ICIM_PREOPEN_OWNER: "cloud" };
  const match = { id: 17, display_title: "icim-dispatch:" + slot.id, head_branch: "main",
    path: ".github/workflows/ic-im-v1-4-daily-digest.yml", event: "workflow_dispatch",
    repository: { full_name: "liuruojiang/codex-daily-automation-probe" }, created_at: "2026-12-09T01:00:08Z" };
  let listing = { total_count: 1, workflow_runs: [match] };
  const posts = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (options.method === "POST") {
      posts.push(JSON.parse(options.body));
      return new Response(null, { status: 204 });
    }
    return Response.json(listing);
  });
  assert.deepEqual(await dispatchIcimPreopen(bindings, slot, slot.scheduledTime + 10000),
    { dispatch_key: slot.id, run_id: 17, status: "attached" });
  listing = { total_count: 2, workflow_runs: [match, { ...match, id: 18 }] };
  await assert.rejects(dispatchIcimPreopen(bindings, slot, slot.scheduledTime + 10000), /Multiple original/);
  listing = { total_count: 2, workflow_runs: [match] };
  await assert.rejects(dispatchIcimPreopen(bindings, slot, slot.scheduledTime + 10000), /incomplete/);
  assert.equal(posts.length, 0);
  listing = { total_count: 0, workflow_runs: [] };
  await dispatchIcimPreopen(bindings, slot, slot.scheduledTime + 10000);
  assert.deepEqual(posts, [{ ref: "main", inputs: { preopen: true, dispatch_key: slot.id } }]);
});

test("the activated morning producer uses its existing private owner and exact dated input", async (t) => {
  const posts = [];
  t.mock.method(globalThis, "fetch", async (url, request) => {
    posts.push({ url, authorization: request.headers.Authorization, body: JSON.parse(request.body) });
    return new Response(null, { status: 204 });
  });
  const stamp = Date.parse("2026-12-09T01:00:00Z");
  const bindings = { ...env, MICROCAP_CLOUD_SOURCE_ENABLED: "true" };
  const [[workflow, inputs]] = quantCloudRequests(quantCloudSlot(stamp).phase, bindings);
  await dispatchQuantCloudSlot(bindings, workflow, inputs, stamp);
  assert.deepEqual(posts, [{
    url: "https://api.github.com/repos/liuruojiang/multi-asset-allocation/actions/workflows/microcap-source-checkpoint.yml/dispatches",
    authorization: "Bearer fixture-suba",
    body: { ref: "main", inputs: { session: "2026-12-09", mode: "source_prepare" } },
  }]);
});

test("Cloud recovery requests only a missing original no-send route", async (t) => {
  const stamp = Date.parse("2026-12-10T06:50:02Z");
  t.mock.method(Date, "now", () => stamp);
  const slot = quantReadOnlyRepairSlot(stamp);
  const bindings = { ...env, ICIM_CLOUD_INTRADAY_ENABLED: "true" };
  const posts = [];
  t.mock.method(globalThis, "fetch", async (url, request) => {
    if (request.method === "POST") {
      posts.push([url, JSON.parse(request.body)]);
      return new Response(null, { status: 204 });
    }
    return Response.json({ total_count: 0, workflow_runs: [] });
  });
  const [[workflow, inputs]] = quantCloudRequests(slot.phase, bindings);
  assert.equal((await repairQuantReadOnly(bindings, workflow, inputs, slot, stamp)).status,
    "requested_missing_original_once");
  assert.deepEqual(posts, [[`https://api.github.com/repos/liuruojiang/codex-daily-automation-probe/actions/workflows/${workflow}/dispatches`, {
    ref: "main", inputs: { cloud_phase: "intraday", dispatch_key: "icim-intraday-2026-12-10" },
  }]]);
  await assert.rejects(repairQuantReadOnly(bindings, "ic-im-v1-4-daily-digest.yml",
    { preopen: true }, slot, stamp), /no-send/);
});

test("Cloud recovery preserves an incomplete receipt and only retries one original infrastructure failure", async (t) => {
  const stamp = Date.parse("2026-12-10T02:15:00Z");
  const slot = quantReadOnlyRepairSlot(stamp);
  const bindings = { ...env, MICROCAP_CLOUD_PREPARE_ENABLED: "true" };
  const [[workflow, inputs]] = quantCloudRequests(slot.phase, bindings);
  const run = { id: 81, run_attempt: 1, status: "completed", conclusion: "timed_out",
    display_title: "microcap-dispatch:microcap-prepare-2026-12-10", event: "workflow_dispatch",
    head_branch: "main", path: ".github/workflows/" + workflow, created_at: "2026-12-10T02:00:05Z",
    repository: { full_name: "liuruojiang/codex-daily-automation-probe" } };
  let assets = 1;
  const posts = [];
  t.mock.method(globalThis, "fetch", async (url, request) => {
    if (request.method === "POST") {
      posts.push(url);
      run.run_attempt = 2;
      return new Response(null, { status: 201 });
    }
    if (url.includes("/workflows/")) return Response.json({ total_count: 1, workflow_runs: [run] });
    if (url.includes("/artifacts")) return Response.json({ total_count: assets });
    return Response.json(run);
  });
  assert.equal((await repairQuantReadOnly(bindings, workflow, inputs, slot, stamp)).status,
    "preserve_existing_receipt");
  assets = 0;
  assert.equal((await repairQuantReadOnly(bindings, workflow, inputs, slot, stamp)).status,
    "requested_original_failed_job_once");
  assert.equal((await repairQuantReadOnly(bindings, workflow, inputs, slot, stamp)).status,
    "attached_existing_run");
  assert.equal(posts.length, 1);
  assert.match(posts[0], /\/runs\/81\/rerun-failed-jobs$/);
});

test("The cutover audit fallback stays on the two original dates and can wait for a receipt", () => {
  const stamp = Date.parse("2026-12-11T03:55:00Z");
  assert.deepEqual(quantCutoverAuditSlot(stamp), {
    id: "quant-cutover-audit-2026-12-11-0415", due: Date.parse("2026-12-11T04:15:00Z"),
  });
  assert.equal(quantCutoverAuditSlot(Date.parse("2026-12-11T06:25:00Z")), null);
  assert.equal(quantCutoverAuditSlot(Date.parse("2027-12-10T02:25:00Z")), null);
});

test("The audit clock attaches to a live audit and only dispatches the private watcher", async (t) => {
  const stamp = Date.parse("2026-12-10T02:25:00Z");
  const slot = quantCutoverAuditSlot(stamp);
  const run = { id: 55, status: "completed", conclusion: "success",
    display_title: "Quant cloud cutover watch scheduled", event: "schedule", head_branch: "main",
    path: ".github/workflows/quant-cutover-watch.yml", created_at: "2026-12-10T02:23:00Z",
    repository: { full_name: "liuruojiang/multi-asset-allocation" } };
  let runs = [run];
  const posts = [];
  t.mock.method(globalThis, "fetch", async (url, request) => {
    if (request.method === "POST") {
      posts.push([url, JSON.parse(request.body)]);
      throw new Error("acknowledgement lost");
    }
    return Response.json({ total_count: runs.length, workflow_runs: runs });
  });
  assert.deepEqual(await runQuantCutoverAudit(env, slot, stamp - 1).catch(error => error.message),
    "Cutover audit fallback is outside its original slot");
  assert.deepEqual(await runQuantCutoverAudit(env, slot, stamp), {
    status: "attached_original_audit", run_id: 55,
  });
  runs = [{ ...run, display_title: "Quant cloud cutover watch proof", event: "workflow_dispatch" }];
  await assert.rejects(runQuantCutoverAudit(env, slot, stamp), /no repeat POST/);
  assert.deepEqual(posts, [[
    "https://api.github.com/repos/liuruojiang/multi-asset-allocation/actions/workflows/quant-cutover-watch.yml/dispatches",
    { ref: "main", inputs: { mode: "live" } },
  ]]);
});
test("14:40 primary and 14:45 fallback share identity, 14:50 only verifies, old ticks retired", async () => {
  const calls = [];
  const bindings = { ICIM_CLOUD_INTRADAY_ENABLED:"true", MICROCAP_CLOUD_INTRADAY_ENABLED:"true",
    QUANT_COLLECTION_RECOVERY_ENABLED:"true", QUANT_CLOUD_SLOT:{async create(value){calls.push(value);}} };
  const cron = "0,5,10,15,20,25,40,45,55 1,2,3,6,7,12,13,14 * * MON-FRI";
  for (const minute of ["10","15","25","40","45","55"])
    await scheduled(cron, "2026-12-22T06:"+minute+":00Z", bindings);
  await scheduled("*/5 * * * *","2026-12-22T06:50:00Z",bindings);
  await scheduled("*/5 * * * *","2026-12-26T06:50:00Z",bindings);
  assert.equal(calls.length,3);
  assert.deepEqual(calls[0],calls[1]);
  assert.equal(calls[0].id,"quant-cloud-intraday-2026-12-22");
  assert.equal(calls[2].id,"quant-cloud-verify-intraday-2026-12-22");
  assert.equal(quantReadOnlyRepairSlot(calls[2].params.scheduledTime).original,calls[0].params.scheduledTime);
});

test("expired retries, late API reads, and retired slots cannot POST", async t => {
  const stamp = Date.parse("2026-12-22T06:50:00Z");
  const slot = quantReadOnlyRepairSlot(stamp);
  const bindings = {...env, ICIM_CLOUD_INTRADAY_ENABLED:"true", MICROCAP_CLOUD_INTRADAY_ENABLED:"true"};
  let posts=0;
  t.mock.method(Date,"now",()=>stamp+300000);
  t.mock.method(globalThis,"fetch",async (url,request)=>{
    if (request.method==="POST") posts++;
    return Response.json({total_count:0,workflow_runs:[]});
  });
  for (const [workflow,inputs] of quantCloudRequests("intraday",bindings)) {
    for (const now of [stamp-300000,stamp+300000,stamp+600000])
      await assert.rejects(repairQuantReadOnly(bindings,workflow,inputs,slot,now),/window/);
    await assert.rejects(repairQuantReadOnly(bindings,workflow,inputs,slot,stamp),/expired/);
    await assert.rejects(dispatchQuantCloudSlot(bindings,workflow,inputs,slot.original),/expired/);
    assert.throws(()=>dispatchQuantCloudSlot(bindings,workflow,inputs,slot.original-1800000),/Invalid/);
  }
  assert.equal(posts,0);
});

test("14:50 refuses a same-key 14:10 original instead of posting a duplicate", async t => {
  const stamp = Date.parse("2026-12-22T06:50:00Z");
  t.mock.method(Date, "now", () => stamp);
  const bindings = {...env, ICIM_CLOUD_INTRADAY_ENABLED:"true"};
  const [route] = quantCloudRequests("intraday", bindings);
  const run = {id:87, event:"workflow_dispatch", head_branch:"main", path:".github/workflows/"+route[0],
    repository:{full_name:"liuruojiang/codex-daily-automation-probe"}, created_at:"2026-12-22T06:10:30Z",
    display_title:"icim-cloud-dispatch:icim-intraday-2026-12-22"};
  let posts = 0;
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (options.method === "POST") { posts++; return new Response(null, {status:204}); }
    const since = new URL(url).searchParams.get("created").slice(2);
    const rows = Date.parse(since) <= Date.parse(run.created_at) ? [run] : [];
    return Response.json({total_count:rows.length, workflow_runs:rows});
  });
  await assert.rejects(repairQuantReadOnly(bindings, ...route, quantReadOnlyRepairSlot(stamp)), /dated dispatch/);
  assert.equal(posts, 0);
});

test("14:50 waits for the other recovery before surfacing a failed route", async () => {
  const bindings = {...env, ICIM_CLOUD_INTRADAY_ENABLED:"true", MICROCAP_CLOUD_INTRADAY_ENABLED:"true"};
  const repair = quantReadOnlyRepairSlot(Date.parse("2026-12-22T06:50:00Z"));
  let finished = false;
  const step = {async do(name) {
    if (name.includes("microcap")) throw Error("read failed");
    await new Promise(resolve => setImmediate(resolve));
    finished = true;
  }};
  await assert.rejects(reconcileCloudRepairs(step, bindings, repair), AggregateError);
  assert.equal(finished, true);
});
