import { closeInstanceId } from "./worker.js";

const CLOSE = "ic-im-v1-4-daily-digest.yml";
const NAV = "icim-fix12-cloud-nav.yml";
const PROBE = "liuruojiang/codex-daily-automation-probe";
const ALLOCATION = "liuruojiang/multi-asset-allocation";
const OWNER = "liuruojiang";
const LEDGER = "ic-im-v1-4-r1-ledger";
const MODEL = "Independently verify both dated full-account NAV results";
const SEAL = "Seal verified candidate for automatic continuation";
const FINAL = "Upload verified FIX12 model NAV";
const MINUTE = 60_000;

const id = (value) => Number.isSafeInteger(value) && value > 0;
const path = (workflow) => ".github/workflows/" + workflow;
const base = (repo) => "https://api.github.com/repos/" + repo + "/actions";
const titleFor = (day, source, readback) =>
  "IC/IM FIX12 close " + day + " " + source.run + "/" + source.attempt + (readback ? " readback" : "");

function api(env, repository, fetcher) {
  const token = repository === PROBE ? env.GITHUB_TOKEN : env.ASHARE_GITHUB_TOKEN;
  if (!token) throw new Error("Missing Actions credential for " + repository);
  const root = base(repository);
  const headers = { Authorization: "Bearer " + token, Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2026-03-10", "Content-Type": "application/json", "User-Agent": "icim-fix12-close" };
  const request = (endpoint, options) =>
    fetcher(root + endpoint, { headers, signal: AbortSignal.timeout(options.method === "POST" ? 45000 : 15000), ...options });
  return {
    async read(endpoint) {
      const response = await request(endpoint, { method: "GET" });
      if (!response.ok) throw new Error("GitHub read " + repository + " failed (" + response.status + ")");
      return response.json();
    },
    async post(endpoint, payload) {
      let response;
      try {
        response = await request(endpoint, { method: "POST",
          ...(payload === undefined ? {} : { body: JSON.stringify(payload) }) });
      } catch (error) {
        console.warn("GitHub mutation acknowledgement unavailable", repository, endpoint, error.name);
        return "unknown";
      }
      if (response.ok) return "accepted";
      // A timeout or server failure can follow a committed write. Use exact readback.
      if (response.status === 408 || response.status === 409 || response.status >= 500) {
        console.warn("GitHub mutation acknowledgement unavailable", repository, endpoint, response.status,
          response.headers.get("x-github-request-id"));
        return "unknown";
      }
      throw new Error("GitHub mutation " + repository + " failed (" + response.status + ")");
    },
  };
}

function original(run, repo, workflow) {
  return id(run.id) && id(run.run_attempt) && run.head_branch === "main" && run.path.split("@", 1)[0] === path(workflow) &&
    run.repository?.full_name === repo && run.head_repository?.full_name === repo &&
    (run.event === "schedule" || (run.event === "workflow_dispatch" && run.actor?.login === OWNER));
}

function rows(payload, key) {
  if (!Array.isArray(payload[key]) || payload[key].length !== payload.total_count) {
    throw new Error("Incomplete GitHub " + key + " listing");
  }
  return payload[key];
}

function artifactIn(payload, name, run) {
  const matches = rows(payload, "artifacts").filter((row) => row.name === name && !row.expired);
  if (matches.length > 1) throw new Error("Ambiguous artifact " + name);
  const candidate = matches[0];
  if (!candidate) return null;
  if (!id(candidate.id) || candidate.workflow_run?.id !== run.id || candidate.workflow_run.head_branch !== "main" ||
      candidate.workflow_run.head_sha !== run.head_sha || !id(candidate.size_in_bytes) ||
      !/^sha256:[0-9a-f]{64}$/.test(candidate.digest)) throw new Error("Artifact identity mismatch for " + name);
  return candidate;
}

async function exactRuns(client, workflow, day) {
  const since = day + "T11:59:00Z";
  return rows(await client.read("/workflows/" + workflow + "/runs?branch=main&per_page=100&created=" +
    encodeURIComponent(">=" + since)), "workflow_runs");
}

async function jobSteps(client, run, name) {
  const data = await client.read("/runs/" + run.id + "/attempts/" + run.run_attempt + "/jobs?per_page=100");
  const jobs = rows(data, "jobs").filter((job) => job.name === name &&
    job.run_id === run.id && job.run_attempt === run.run_attempt && job.head_sha === run.head_sha);
  if (jobs.length !== 1) throw new Error("No unique original " + name + " job for " + run.id);
  return jobs[0].steps;
}

export async function findClose(env, day, fetcher = fetch) {
  const client = api(env, PROBE, fetcher);
  const candidates = (await exactRuns(client, CLOSE, day)).filter((run) => original(run, PROBE, CLOSE) &&
    run.status === "completed" && ["success", "failure"].includes(run.conclusion) &&
    (run.display_title === "icim-dispatch:icim-close-" + day ||
      (run.event === "schedule" && run.created_at.slice(0, 10) === day)));
  const dated = candidates.filter((run) => run.display_title === "icim-dispatch:icim-close-" + day);
  for (const run of [...dated, ...candidates.filter((run) => run.event === "schedule")]) {
    const archive = artifactIn(await client.read("/runs/" + run.id + "/artifacts?per_page=100"), LEDGER, run);
    if (!archive) continue;
    const steps = await jobSteps(client, run, "send");
    const upload = steps.find((step) => step.name === "Upload successful ledger" && step.conclusion === "success");
    if (!upload || !(upload.started_at <= archive.created_at && archive.created_at <= upload.completed_at)) continue;
    // The original Python admission verifies the ledger bytes, exact trade date, and full close provenance.
    return { run: run.id, attempt: run.run_attempt, ledger_artifact: archive.id };
  }
  return null;
}

export async function findPublished(env, day, fetcher = fetch) {
  const client = api(env, ALLOCATION, fetcher);
  const name = "icim-fix12-model-nav-" + day;
  const payload = await client.read("/artifacts?per_page=100&name=" + name);
  const entries = rows(payload, "artifacts").filter((entry) => entry.name === name && !entry.expired &&
    entry.workflow_run?.head_branch === "main");
  if (entries.length > 1) throw new Error("Competing official returns for " + day);
  if (!entries.length) return null;
  const run = await client.read("/runs/" + entries[0].workflow_run.id);
  if (!original(run, ALLOCATION, NAV)) throw new Error("Unexpected producer identity for " + day);
  if (run.status !== "completed" || run.conclusion !== "success") return null;
  const archive = artifactIn({ artifacts: entries, total_count: 1 }, name, run);
  const steps = await jobSteps(client, run, "publish");
  const upload = steps.find((step) => step.name === FINAL && step.conclusion === "success");
  if (!upload || !(upload.started_at <= archive.created_at && archive.created_at <= upload.completed_at)) {
    throw new Error("Published NAV has no matching original upload");
  }
  return { run: run.id, attempt: run.run_attempt, nav_artifact: archive.id, digest: archive.digest };
}

export async function findNavRun(env, day, source, readback, fetcher = fetch) {
  const client = api(env, ALLOCATION, fetcher);
  const matching = (await exactRuns(client, NAV, day)).filter((run) => original(run, ALLOCATION, NAV) &&
    run.event === "workflow_dispatch" && run.display_title === titleFor(day, source, readback));
  if (matching.length > 1) throw new Error("Multiple original producer dispatches for " + day);
  return matching[0] ?? null;
}

export async function requestNav(env, day, source, readback, fetcher = fetch) {
  const client = api(env, ALLOCATION, fetcher);
  const open = await findNavRun(env, day, source, readback, fetcher);
  if (open) return { request: "existing", run: open.id };
  const request = await client.post("/workflows/" + NAV + "/dispatches", {
    ref: "main",
    inputs: { date: day, publish_today: true, signal_run: String(source.run),
      signal_attempt: String(source.attempt), verify_existing: readback },
  });
  return { request };
}

export async function retryDecision(env, day, run, fetcher = fetch) {
  if (!original(run, ALLOCATION, NAV) || run.status !== "completed") return "observe";
  if (run.conclusion === "success") return "check_publication";
  if (!["failure", "cancelled", "timed_out", "startup_failure"].includes(run.conclusion)) return "blocked";
  if (run.run_attempt >= 3) return "attempt_limit";
  const client = api(env, ALLOCATION, fetcher);
  const data = await client.read("/runs/" + run.id + "/attempts/" + run.run_attempt + "/jobs?per_page=100");
  const release = rows(data, "jobs").filter((job) => job.name === "publish");
  if (release.length === 0) return "retry_setup";
  if (release.length !== 1 || release[0].run_id !== run.id || release[0].run_attempt !== run.run_attempt ||
      release[0].head_sha !== run.head_sha) throw new Error("Invalid failed publication job identity");
  const steps = release[0].steps;
  const model = steps.find((step) => step.name === MODEL);
  if (!model?.started_at || model.conclusion === "skipped") return "retry_setup";
  const seal = steps.find((step) => step.name === SEAL && step.conclusion === "success");
  const listing = await client.read("/runs/" + run.id + "/artifacts?per_page=100");
  const prepared = artifactIn(listing, "icim-fix12-prepared-" + day + "-" + run.run_attempt, run);
  return seal && prepared && seal.started_at <= prepared.created_at && prepared.created_at <= seal.completed_at
    ? "retry_sealed" : "blocked_unsealed_account";
}

export async function rerunNav(env, run, fetcher = fetch) {
  const client = api(env, ALLOCATION, fetcher);
  const actual = await client.read("/runs/" + run.id);
  if (!original(actual, ALLOCATION, NAV) || actual.status !== "completed" ||
      actual.conclusion === "success" || actual.run_attempt !== run.run_attempt) return "already_advanced";
  return client.post("/runs/" + run.id + "/rerun-failed-jobs");
}

export async function runNavContinuation(event, step, env, nonRetryable) {
  const scheduledTime = event.payload?.scheduledTime;
  const readback = event.payload?.verifyExisting === true;
  const reconcileRun = event.payload?.reconcileRun;
  if (reconcileRun !== undefined && (!readback || !id(reconcileRun))) {
    throw nonRetryable("Only an existing acceptance run can be reconciled explicitly");
  }
  if (!id(scheduledTime)) throw nonRetryable("Invalid scheduled IC/IM close");
  const slot = new Date(scheduledTime);
  const day = slot.toISOString().slice(0, 10);
  const expectedId = readback ? "icim-fix12-acceptance-" + day + (reconcileRun ? "-resume" : "")
    : closeInstanceId(scheduledTime);
  if (slot.toISOString() !== day + "T12:00:00.000Z" || slot.getUTCDay() === 0 || slot.getUTCDay() === 6 ||
      event.instanceId !== expectedId) throw nonRetryable("IC/IM close date and durable instance differ");

  const readPolicy = { retries: { limit: 3, delay: "10 seconds" }, timeout: "1 minute" };
  const writePolicy = { retries: { limit: 0, delay: "1 second" }, timeout: "2 minutes" };
  const ledger = await step.do("Wait for original close ledger", {
    retries: { limit: 45, delay: "2 minutes" }, timeout: "1 minute",
  }, async () => {
    if (Date.now() > scheduledTime + 150 * MINUTE) throw nonRetryable("No original close ledger in the publication window");
    const ready = await findClose(env, day);
    if (!ready) throw new Error("Waiting for the original dated close ledger");
    return ready;
  });
  const initial = await step.do("Reconcile exact date before account work", readPolicy, async () => {
    const existing = await findPublished(env, day);
    if (readback && !existing) throw nonRetryable("Readback acceptance requires today's previously published NAV");
    return { existing };
  });
  if (initial.existing && !readback) return { day, ledger, ...initial, result: "already_published" };

  const dispatch = reconcileRun
    ? await step.do("Attach to the existing acceptance run", readPolicy, async () => {
      const original = await findNavRun(env, day, ledger, true);
      if (original?.id !== reconcileRun) throw nonRetryable("Existing acceptance run identity changed");
      return { request: "existing", run: reconcileRun };
    })
    : await step.do("Submit or attach to original producer", writePolicy, () => requestNav(env, day, ledger, readback));
  let retryAttempt = 0;
  for (let poll = 0; poll < 72; poll += 1) {
    const state = await step.do("Observe original producer " + poll, readPolicy, async () => {
      const published = await findPublished(env, day);
      if (!readback && published) return { result: "published", published };
      const run = await findNavRun(env, day, ledger, readback);
      if (!run) return { result: "waiting_for_dispatch" };
      if (readback && run.status === "completed" && run.conclusion === "success") {
        if (!published || published.nav_artifact !== initial.existing.nav_artifact ||
            published.digest !== initial.existing.digest) throw nonRetryable("Original NAV changed during readback");
        const client = api(env, ALLOCATION, fetch);
        const steps = await jobSteps(client, run, "publish");
        const gate = steps.find((step) => step.name === "Validate the original close before restoring the account engine");
        if (run.run_attempt < 2 || gate?.conclusion !== "success" || steps.some((step) => [MODEL, FINAL].includes(step.name) &&
            step.conclusion !== "skipped")) throw nonRetryable("Readback unexpectedly entered account production");
        return { result: "readback_after_interruption", published, readback_run: run.id, readback_attempt: run.run_attempt };
      }
      const decision = await retryDecision(env, day, run);
      return { result: decision, run: { id: run.id, run_attempt: run.run_attempt } };
    });
    if (["published", "readback_after_interruption"].includes(state.result)) return { day, ledger, ...initial, dispatch, ...state };
    if (["blocked", "blocked_unsealed_account", "attempt_limit"].includes(state.result)) {
      throw nonRetryable("Original IC/IM date " + day + " remains pending: " + state.result + " on run " + state.run.id);
    }
    if (state.result.startsWith("retry_") && state.run.run_attempt > retryAttempt) {
      retryAttempt = state.run.run_attempt;
      await step.sleep("Let GitHub settle attempt " + retryAttempt, "45 seconds");
      await step.do("Continue original producer attempt " + retryAttempt, writePolicy, () => rerunNav(env, state.run));
    }
    await step.sleep("Wait for exact NAV and attempt " + poll, readback ? "15 seconds" : "2 minutes");
  }
  throw nonRetryable("No verified IC/IM publication for " + day + "; recorded dispatch outcome: " + dispatch.request);
}
