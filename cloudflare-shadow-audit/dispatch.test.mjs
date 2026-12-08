import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {matchingDispatches, runnerObservation} from "./dispatch_contract.mjs";

import {join} from "node:path";
const read = name => JSON.parse(readFileSync(join(process.env.SHADOW_EVIDENCE, "cloudflare-independent-shadow-20261208", name)));
const ready = read("ready-cloudflare-receipt.json").output;
const delayedJobs = read("github-48063477100-jobs.json").jobs;
const normalJob = read("github-48063477203-jobs.json").jobs[0];
const normalRun = read("github-48063477203-run.json");
const target = Date.parse(ready.release);
const criteria = {runKey: ready.runKey, branch: normalRun.head_branch, target, cutoff: target + 35000};

test("original admitted job and waiting job use real runner assignment", () => {
  assert.equal(runnerObservation([normalJob], criteria).verdict, "runner_admitted");
  assert.equal(runnerObservation(delayedJobs, criteria).verdict, "waiting");
  assert.ok(delayedJobs[0].started_at);
  assert.equal(runnerObservation([{...normalJob, conclusion: "failure"}], criteria).verdict, "receiver_failed");
});
test("clock drift and multiple jobs are not accepted", () => {
  assert.equal(runnerObservation([normalJob, normalJob], criteria).verdict, "ambiguous_receiver");
  const at = n => new Date(target + n).toISOString();
  assert.equal(runnerObservation([{...normalJob, started_at: at(-1000)}], criteria).verdict, "receiver_clock_invalid");
  assert.equal(runnerObservation([{...normalJob, started_at: at(36000)}], criteria).verdict, "runner_admitted_late");
});
test("ambiguous response lookup accepts only exact identity and original bot attempt", () => {
  assert.equal(matchingDispatches([normalRun], criteria).length, 1);
  assert.deepEqual(matchingDispatches([{...normalRun, run_attempt: 2}, {...normalRun, head_branch: "main"},
    {...normalRun, actor: {login: "human"}}, {...normalRun, created_at: new Date(target - 1000).toISOString()}],
    criteria), []);
});

async function exercise(replies) {
  const file = new URL("./worker.mjs", import.meta.url);
  const source = readFileSync(file, "utf8")
    .replace('import { WorkflowEntrypoint } from "cloudflare:workers";',
             'class WorkflowEntrypoint { constructor() { this.env = {PROBE_ACTIONS_TOKEN:"fixture"}; } }')
    .replace('import { NonRetryableError } from "cloudflare:workflows";', 'class NonRetryableError extends Error {}')
    .replace('"./dispatch_contract.mjs"', JSON.stringify(new URL("./dispatch_contract.mjs", import.meta.url).href));
  const module = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));
  let now = target, posts = 0, reads = 0;
  const oldNow = Date.now, DateClass = globalThis.Date, oldFetch = globalThis.fetch;
  globalThis.Date = class extends DateClass {
    constructor(...args) { super(...(args.length ? args : [now])); }
    static now() { return now; }
  };
  globalThis.fetch = async (url, options) => {
    if (options.method === "POST") { posts++; return replies.post(); }
    reads++;
    return url.includes("/jobs") ? Response.json({jobs: [normalJob]})
      : Response.json({workflow_runs: replies.runs, total_count: replies.runs.length});
  };
  try {
    const step = {sleepUntil: async () => {}, sleep: async (_, ms) => { now += ms; },
                  do: async (_, opts, callback) => { assert.equal(opts.retries.limit, 0); return callback(); }};
    const result = await new module.IndependentClock().run({
      instanceId: ready.runKey, payload: {mode: ready.mode, release: ready.release}}, step);
    return {result, posts, reads};
  } finally {
    globalThis.Date = DateClass;
    globalThis.fetch = oldFetch;
  }
}

test("lost HTTP acknowledgment is reconciled without a second POST", async () => {
  const {result, posts} = await exercise({post: () => { throw Error("connection reset"); }, runs: [normalRun]});
  assert.equal(result.status, "runner_admitted");
  assert.equal(result.reconciled, true);
  assert.equal(posts, 1);
});
test("accepted with empty response and no matching run remains unresolved", async () => {
  const {result, posts, reads} = await exercise({post: () => new Response(null, {status: 204}), runs: []});
  assert.equal(result.status, "dispatch_unresolved");
  assert.equal(posts, 1);
  assert.ok(reads > 1);
});
test("duplicate matches are never reported as a single accepted slot", async () => {
  const {result, posts} = await exercise({post: () => new Response(null, {status: 500}), runs: [normalRun, normalRun]});
  assert.equal(result.status, "ambiguous_dispatch");
  assert.equal(posts, 1);
});
