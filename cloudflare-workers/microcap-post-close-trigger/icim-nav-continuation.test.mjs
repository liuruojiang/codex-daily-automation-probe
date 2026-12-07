import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "./worker.js";
import { requestNav, retryDecision, rerunNav, runNavContinuation } from "./icim-nav-continuation.js";

const day = "2026-12-07";
const time = Date.parse(day + "T12:00:00Z");
const repo = "liuruojiang/multi-asset-allocation";
const probe = "liuruojiang/codex-daily-automation-probe";
const env = { ASHARE_GITHUB_TOKEN: "test-allocation", GITHUB_TOKEN: "test-probe" };
const producerSha = "a".repeat(40);
const title = "IC/IM FIX12 close 2026-12-07 810001/1";
const navWorkflow = ".github/workflows/icim-fix12-cloud-nav.yml";
const model = "Independently verify both dated full-account NAV results";
const seal = "Seal verified candidate for automatic continuation";
const uploaded = day + "T12:52:30Z";
const stepTimes = { started_at: day + "T12:52:00Z", completed_at: day + "T12:53:00Z" };

function producer(fields = {}) {
  return { id: 810002, run_attempt: 1, display_title: title, status: "completed", conclusion: "failure",
    head_branch: "main", head_sha: producerSha, path: navWorkflow, event: "workflow_dispatch", actor: { login: "liuruojiang" },
    repository: { full_name: repo }, head_repository: { full_name: repo }, ...fields };
}

function artifact(name, run = producer()) {
  return { id: 820001, name, created_at: uploaded, expired: false,
    size_in_bytes: 1024, digest: "sha256:" + "b".repeat(64),
    workflow_run: { id: run.id, head_sha: run.head_sha, head_branch: "main" } };
}

const listing = (key, values) => Response.json({ total_count: values.length, [key]: values });

function job(run, name, steps) {
  return { name, run_id: run.id, head_sha: run.head_sha, run_attempt: run.run_attempt, steps };
}

test("the original 20:00 slot and both fallback slots share one durable date", async () => {
  const created = [];
  const scope = { ICIM_FIX12_DURABLE_CLOSE_ENABLED: "true", GITHUB_TOKEN: "test-probe",
    ICIM_FIX12_NAV: { async create(x) { created.push(x); }, get() { assert.fail("unexpected fallback"); } } };
  const closeRequests = [];
  const oldFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    closeRequests.push([url, JSON.parse(options.body).inputs.dispatch_key]);
    return new Response(null, { status: 204 });
  };
  try {
    for (const [clock, cron] of [["12:00", "0 8,12 * * MON-FRI"],
                                 ["12:30", "30,50 9,10,11,12 * * MON-FRI"],
                                 ["12:50", "30,50 9,10,11,12 * * MON-FRI"]]) {
      const promises = [];
      await worker.scheduled({ cron, scheduledTime: Date.parse(day + "T" + clock + ":00Z") },
        scope, { waitUntil: (promise) => promises.push(promise) });
      await Promise.all(promises);
    }
  } finally {
    globalThis.fetch = oldFetch;
  }
  assert.deepEqual(closeRequests, [[
    "https://api.github.com/repos/liuruojiang/codex-daily-automation-probe/actions/workflows/ic-im-v1-4-daily-digest.yml/dispatches",
    "icim-close-2026-12-07",
  ]]);
  assert.deepEqual(created, Array(3).fill({ id: "icim-fix12-close-" + day, params: { scheduledTime: time } }));
});

test("failure before compute resumes the same run and an unsealed computation does not replay", async () => {
  const run = producer();
  for (const [steps, staged, expected] of [
    [[{ name: model, conclusion: "skipped", started_at: stepTimes.started_at }], [], "retry_setup"],
    [[{ name: model, conclusion: "failure", ...stepTimes }], [], "blocked_unsealed_account"],
    [[{ name: model, conclusion: "success", ...stepTimes }, { name: seal, conclusion: "success", ...stepTimes }],
      [artifact("icim-fix12-prepared-" + day + "-1")], "retry_sealed"],
  ]) {
    const calls = [];
    const fetcher = async (url, options) => {
      calls.push([url, options.method]);
      if (url.includes("/jobs?")) return listing("jobs", [job(run, "publish", steps)]);
      if (url.includes("/artifacts?")) return listing("artifacts", staged);
      if (options.method === "POST") return new Response(null, { status: 201 });
      return Response.json(run);
    };
    assert.equal(await retryDecision(env, day, run, fetcher), expected);
    if (expected.startsWith("retry_")) {
      assert.equal(await rerunNav(env, run, fetcher), "accepted");
      assert.match(calls.at(-1)[0], /runs\/810002\/rerun-failed-jobs$/);
    } else {
      assert.ok(calls.every(([, method]) => method === "GET"));
    }
  }
});

test("unknown dispatch is recorded without a second POST; exact accepted run is attached", async () => {
  const ledger = { run: 810001, attempt: 1 };
  const writes = [];
  const fetcher = async (url, options) => {
    if (options.method === "GET") return listing("workflow_runs", []);
    writes.push(JSON.parse(options.body));
    throw new Error("response lost");
  };
  assert.deepEqual(await requestNav(env, day, ledger, false, fetcher), { request: "unknown" });
  assert.deepEqual(writes, [{ ref: "main", inputs: { date: day, publish_today: true, verify_existing: false,
    signal_run: "810001", signal_attempt: "1" } }]);
  assert.deepEqual(await requestNav(env, day, ledger, false, async (_url, options) => {
    assert.equal(options.method, "GET");
    return listing("workflow_runs", [producer()]);
  }), { request: "existing", run: 810002 });
});

test("same dated interruption resumes readback against the original artifact, with no NAV publication", async () => {
  const original = producer({ conclusion: "success", display_title: "IC/IM FIX12 cloud model NAV" });
  const close = producer({ id: 810001, conclusion: "success",
    path: ".github/workflows/ic-im-v1-4-daily-digest.yml",
    repository: { full_name: probe }, head_repository: { full_name: probe },
    display_title: "icim-dispatch:icim-close-" + day });
  const interrupted = producer({ id: 810003, conclusion: "failure", display_title: title + " readback" });
  const readback = { ...interrupted, conclusion: "success", run_attempt: 2 };
  const requests = [];
  const oldFetch = globalThis.fetch;
  const oldNow = Date.now;
  let reruns = 0;
  let writes = 0;
  globalThis.fetch = async (url, options) => {
    requests.push(url);
    if (url.endsWith("/runs/810003/rerun-failed-jobs")) {
      assert.equal(options.method, "POST");
      assert.equal(options.body, undefined);
      reruns++;
      return new Response(null, { status: 201 });
    }
    if (options.method === "POST") {
      writes++;
      assert.equal(JSON.parse(options.body).inputs.verify_existing, true);
      return new Response(null, { status: 204 });
    }
    if (url.includes("/workflows/ic-im-")) return listing("workflow_runs", [close]);
    if (url.includes("/workflows/icim-fix12-")) return listing("workflow_runs", writes ? [reruns ? readback : interrupted] : []);
    if (url.includes("/runs/810001/artifacts?")) return listing("artifacts", [artifact("ic-im-v1-4-r1-ledger", close)]);
    if (url.includes("/runs/810001/attempts/")) {
      return listing("jobs", [job(close, "send", [{ name: "Upload successful ledger", conclusion: "success", ...stepTimes }])]);
    }
    if (url.includes("/actions/artifacts?")) return listing("artifacts", [artifact("icim-fix12-model-nav-" + day)]);
    if (url.includes("/runs/810002/attempts/")) {
      return listing("jobs", [job(original, "publish", [{ name: "Upload verified FIX12 model NAV", conclusion: "success", ...stepTimes }])]);
    }
    if (url.endsWith("/runs/810002")) return Response.json(original);
    if (url.endsWith("/runs/810003")) return Response.json(interrupted);
    if (url.includes("/runs/810003/attempts/1/")) {
      return listing("jobs", [job(interrupted, "publish", [
        { name: "Validate the original close before restoring the account engine", conclusion: "failure" },
        { name: model, conclusion: "skipped" },
      ])]);
    }
    if (url.includes("/runs/810003/attempts/2/")) {
      return listing("jobs", [job(readback, "publish", [
        { name: "Validate the original close before restoring the account engine", conclusion: "success" },
        { name: model, conclusion: "skipped" }, { name: "Upload verified FIX12 model NAV", conclusion: "skipped" },
      ])]);
    }
    assert.fail("Unexpected URL " + url);
  };
  Date.now = () => time + 70 * 60_000;
  const steps = {
    do(_name, _config, callback) { return callback(); },
    sleep() {},
  };
  try {
    const result = await runNavContinuation({ instanceId: "icim-fix12-acceptance-" + day,
      payload: { scheduledTime: time, verifyExisting: true } }, steps, env, (message) => new Error(message));
    assert.equal(reruns, 1);
    assert.equal(writes, 1);
    assert.equal(result.readback_attempt, 2);
    assert.equal(result.published.nav_artifact, 820001);
    assert.equal(result.readback_run, 810003);
    assert.equal(requests.filter((url) => url.includes("/runs/810001/artifacts")).length, 1);
  } finally {
    globalThis.fetch = oldFetch;
    Date.now = oldNow;
  }
});
