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
const PREDECESSOR = "Validate the previous FIX12 publication and checkpoint";
const PREDECESSOR_HINT = "Record the missing FIX12 predecessor";
const CHECKPOINT = "Upload verified FIX12 model checkpoint";
const MINUTE = 60_000;
const CLOSE_WINDOW = 150 * MINUTE;
const LATE_LEDGER_WINDOW = 18 * 60 * MINUTE;
const PRODUCER_WINDOW = 19 * 60 * MINUTE;
const ATTEMPTS = [1, 2, 3];

class GitHubReadError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
    this.temporary = status === undefined || status === 408 || status === 429 || status >= 500;
  }
}

function retryDelay(response) {
  const limit = response.headers.get("retry-after");
  return /^\d+$/.test(limit ?? "") ? Math.max(1, Number(limit)) : 60;
}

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
      try {
        const response = await request(endpoint, { method: "GET" });
        if (!response.ok) throw new GitHubReadError("GitHub read " + repository + " failed (" + response.status + ")", response.status);
        return await response.json();
      } catch (error) {
        if (error instanceof GitHubReadError) throw error;
        throw new GitHubReadError("GitHub response unavailable for " + repository + endpoint);
      }
    },
    async post(endpoint, payload) {
      let response;
      try {
        response = await request(endpoint, { method: "POST",
          ...(payload === undefined ? {} : { body: JSON.stringify(payload) }) });
      } catch (error) {
        console.warn("GitHub mutation acknowledgement unavailable", repository, endpoint, error.name);
        return { request: "unknown" };
      }
      if (response.ok) {
        // Response parsing must not turn an accepted mutation into a retransmission.
        if (response.status === 200 && endpoint.endsWith("/dispatches")) {
          try {
            const { workflow_run_id: run } = await response.json();
            if (id(run)) return { request: "accepted", run };
          } catch { /* Reconcile by the exact dated dispatch title. */ }
        }
        return { request: "accepted" };
      }
      if (response.status === 429) return { request: "rate_limited", waitSeconds: retryDelay(response) };
      // A timeout or server failure can follow a committed write. Use exact readback.
      if (response.status === 408 || response.status === 409 || response.status >= 500) {
        console.warn("GitHub mutation acknowledgement unavailable", repository, endpoint, response.status,
          response.headers.get("x-github-request-id"));
        return { request: "unknown" };
      }
      throw new Error("GitHub mutation " + repository + " failed (" + response.status + ")");
    },
  };
}

function original(run, repo, workflow) {
  return id(run.id) && id(run.run_attempt) && run.head_branch === "main" &&
    typeof run.path === "string" && run.path.split("@", 1)[0] === path(workflow) &&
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

async function originalAttempt(client, repo, workflow, run, attempt) {
  const metadata = attempt === run.run_attempt
    ? run : await client.read("/runs/" + run.id + "/attempts/" + attempt);
  if (!original(metadata, repo, workflow) || metadata.id !== run.id ||
      metadata.head_sha !== run.head_sha || metadata.run_attempt !== attempt) {
    throw new Error("Unexpected attempt identity for run " + run.id);
  }
  return metadata;
}

export async function findClose(env, day, fetcher = fetch) {
  const client = api(env, PROBE, fetcher);
  const candidates = (await exactRuns(client, CLOSE, day)).filter((run) => original(run, PROBE, CLOSE) &&
    (run.run_attempt > 1 || run.status === "completed" && ["success", "failure"].includes(run.conclusion)) &&
    (run.display_title === "icim-dispatch:icim-close-" + day ||
      (run.event === "schedule" && run.created_at.slice(0, 10) === day)));
  const dated = candidates.filter((run) => run.display_title === "icim-dispatch:icim-close-" + day);
  for (const run of [...dated, ...candidates.filter((run) => run.event === "schedule")]) {
    const archive = artifactIn(await client.read("/runs/" + run.id + "/artifacts?per_page=100"), LEDGER, run);
    if (!archive) continue;
    // An independent late rerun cannot erase an earlier verified upload.
    const attempts = [...new Set([run.run_attempt, ...ATTEMPTS.filter((number) => number < run.run_attempt)])];
    for (const attempt of attempts) {
      const metadata = await originalAttempt(client, PROBE, CLOSE, run, attempt);
      if (metadata.status !== "completed" || !["success", "failure"].includes(metadata.conclusion)) continue;
      const steps = await jobSteps(client, metadata, "send");
      const upload = steps.find((step) => step.name === "Upload successful ledger" && step.conclusion === "success");
      if (!upload || !(upload.started_at <= archive.created_at && archive.created_at <= upload.completed_at)) continue;
      // Python admission verifies ledger bytes, exact trade date, and full provenance.
      return { run: run.id, attempt, ledger_artifact: archive.id };
    }
  }
  return null;
}

export async function findPublished(env, day, fetcher = fetch) {
  const client = api(env, ALLOCATION, fetcher);
  const legacy = "icim-fix12-model-nav-" + day;
  const names = [legacy, ...ATTEMPTS.map((number) => legacy + "-" + number)];
  const entries = (await Promise.all(names.map(async (name) => rows(
    await client.read("/artifacts?per_page=100&name=" + name), "artifacts",
  ).filter((entry) => entry.name === name && !entry.expired && entry.workflow_run?.head_branch === "main")))).flat();
  const accepted = [];
  for (const entry of entries) {
    const run = await client.read("/runs/" + entry.workflow_run.id);
    if (!original(run, ALLOCATION, NAV)) throw new Error("Unexpected producer identity for " + day);
    const archive = artifactIn({ artifacts: [entry], total_count: 1 }, entry.name, run);
    const attempts = entry.name === legacy
      ? ATTEMPTS.filter((number) => number <= run.run_attempt)
      : [Number(entry.name.slice(legacy.length + 1))];
    for (const attempt of attempts) {
      if (attempt > run.run_attempt) throw new Error("Future NAV attempt for " + day);
      const metadata = await originalAttempt(client, ALLOCATION, NAV, run, attempt);
      if (metadata.status !== "completed" || metadata.conclusion !== "success") continue;
      const steps = await jobSteps(client, metadata, "publish");
      const upload = steps.find((step) => step.name === FINAL && step.conclusion === "success");
      if (upload && upload.started_at <= archive.created_at && archive.created_at <= upload.completed_at) {
        accepted.push({ run: run.id, attempt, nav_artifact: archive.id, digest: archive.digest });
      } else if (entry.name !== legacy) {
        throw new Error("Published NAV has no matching original upload");
      }
    }
  }
  if (accepted.length > 1) throw new Error("Competing successful official returns for " + day);
  return accepted[0] ?? null;
}

export async function findNavRun(env, day, source, readback, fetcher = fetch, knownRun) {
  const client = api(env, ALLOCATION, fetcher);
  const matches = (run) => original(run, ALLOCATION, NAV) && run.event === "workflow_dispatch" &&
    run.display_title === titleFor(day, source, readback);
  if (knownRun) {
    try {
      const verified = await client.read("/runs/" + knownRun);
      if (verified.id !== knownRun || !matches(verified)) throw new Error("Dispatch acknowledgement identity differs");
      return verified;
    } catch (error) {
      if (!(error instanceof GitHubReadError) || error.status !== 404) throw error;
    }
  }
  const matching = (await exactRuns(client, NAV, day)).filter(matches);
  if (matching.length > 1) throw new Error("Multiple original producer dispatches for " + day);
  return matching[0] ?? null;
}

export async function requestNav(env, day, source, readback, fetcher = fetch) {
  const client = api(env, ALLOCATION, fetcher);
  try {
    const open = await findNavRun(env, day, source, readback, fetcher);
    if (open) return { request: "existing", run: open.id };
  } catch (error) {
    if (error instanceof GitHubReadError && error.temporary) return { request: "preflight_unavailable", waitSeconds: 15 };
    throw error;
  }
  return client.post("/workflows/" + NAV + "/dispatches", {
    ref: "main",
    inputs: { date: day, publish_today: true, signal_run: String(source.run),
      signal_attempt: String(source.attempt), verify_existing: readback },
  });
}

async function predecessorAvailable(env, day, client, fetcher) {
  const proof = await findPublished(env, day, fetcher);
  if (!proof) return false;
  const run = await client.read("/runs/" + proof.run);
  const metadata = await originalAttempt(client, ALLOCATION, NAV, run, proof.attempt);
  const checkpoint = artifactIn(await client.read("/runs/" + proof.run + "/artifacts?per_page=100"),
    "icim-fix12-cloud-checkpoint-" + day + "-" + proof.attempt, metadata);
  if (!checkpoint) return false;
  const steps = await jobSteps(client, metadata, "publish");
  const upload = steps.find((step) => step.name === CHECKPOINT && step.conclusion === "success");
  return !!upload && upload.started_at <= checkpoint.created_at && checkpoint.created_at <= upload.completed_at;
}

function missingPredecessor(run, day, steps, listing) {
  const upload = steps.find((step) => step.name === PREDECESSOR_HINT && step.conclusion === "success");
  if (!upload) return null;
  const matches = rows(listing, "artifacts").filter((entry) => !entry.expired &&
    /^icim-fix12-waiting-predecessor-\d{4}-\d{2}-\d{2}-[1-3]$/.test(entry.name) &&
    entry.name.endsWith("-" + run.run_attempt));
  if (matches.length !== 1) throw new Error("Missing predecessor receipt is not unique");
  const hint = artifactIn({ artifacts: matches, total_count: 1 }, matches[0].name, run);
  const previousDay = hint.name.slice("icim-fix12-waiting-predecessor-".length, -2);
  if (!(previousDay < day && upload.started_at <= hint.created_at && hint.created_at <= upload.completed_at)) {
    throw new Error("Missing predecessor receipt does not match its original attempt");
  }
  return previousDay;
}

export async function retryDecision(env, day, run, fetcher = fetch) {
  if (!original(run, ALLOCATION, NAV) || run.status !== "completed") return { result: "observe" };
  if (run.conclusion === "success") return { result: "check_publication" };
  if (!["failure", "cancelled", "timed_out", "startup_failure"].includes(run.conclusion)) return { result: "blocked" };
  if (run.run_attempt >= 3) return { result: "attempt_limit" };
  const client = api(env, ALLOCATION, fetcher);
  const data = await client.read("/runs/" + run.id + "/attempts/" + run.run_attempt + "/jobs?per_page=100");
  const release = rows(data, "jobs").filter((job) => job.name === "publish");
  if (release.length === 0) return { result: "retry_setup" };
  if (release.length !== 1 || release[0].run_id !== run.id || release[0].run_attempt !== run.run_attempt ||
      release[0].head_sha !== run.head_sha) throw new Error("Invalid failed publication job identity");
  const steps = release[0].steps;
  if (steps.some((step) => step.name === PREDECESSOR && step.conclusion === "failure") &&
      steps.some((step) => step.name === PREDECESSOR_HINT && step.conclusion === "success")) {
    const previousDay = missingPredecessor(run, day, steps,
      await client.read("/runs/" + run.id + "/artifacts?per_page=100"));
    const available = await predecessorAvailable(env, previousDay, client, fetcher);
    return { result: available ? "retry_setup" : "wait_predecessor", previousDay };
  }
  const model = steps.find((step) => step.name === MODEL);
  if (!model?.started_at || model.conclusion === "skipped") return { result: "retry_setup" };
  const seal = steps.find((step) => step.name === SEAL && step.conclusion === "success");
  const listing = await client.read("/runs/" + run.id + "/artifacts?per_page=100");
  const prepared = artifactIn(listing, "icim-fix12-prepared-" + day + "-" + run.run_attempt, run);
  const verified = seal && prepared && seal.started_at <= prepared.created_at && prepared.created_at <= seal.completed_at;
  return { result: verified ? "retry_sealed" : "blocked_unsealed_account" };
}

export async function rerunNav(env, run, fetcher = fetch) {
  const client = api(env, ALLOCATION, fetcher);
  let actual;
  try {
    actual = await client.read("/runs/" + run.id);
  } catch (error) {
    if (error instanceof GitHubReadError && error.temporary) return { request: "preflight_unavailable", waitSeconds: 15 };
    throw error;
  }
  if (!original(actual, ALLOCATION, NAV) || actual.status !== "completed" ||
      actual.conclusion === "success" || actual.run_attempt !== run.run_attempt) return { request: "already_advanced" };
  return client.post("/runs/" + run.id + "/rerun-failed-jobs");
}

function didNotWrite(result) {
  return ["rate_limited", "preflight_unavailable", "expired_before_write"].includes(result.request);
}

async function boundedWrite(step, name, writePolicy, cutoff, send) {
  for (let number = 1; ; number++) {
    const label = number === 1 ? name : name + " after proven rejection " + number;
    const { observedAt, result } = await step.do(label, writePolicy, async () => {
      const observedAt = Date.now();
      return { observedAt, result: observedAt >= cutoff ? { request: "expired_before_write" } : await send() };
    });
    if (!didNotWrite(result) || result.request === "expired_before_write") return result;
    // Four quick attempts are enough to cover ordinary jitter. Subsequent
    // proven rejections stay with this instance and switch to low-rate checks.
    const delay = Math.max(result.waitSeconds * 1000, number >= 4 ? 15 * MINUTE : 0);
    if (observedAt + delay >= cutoff) return result;
    await step.sleep("Wait before retrying " + label, delay);
  }
}

async function waitForLedger(step, env, day, scheduledTime, readback, nonRetryable) {
  const cutoff = scheduledTime + (readback ? CLOSE_WINDOW : LATE_LEDGER_WINDOW);
  // Each observation is durable and uses its recorded clock to choose the next
  // wait when Workflows replay the execution after an interruption.
  for (let number = 0; number < 155; number++) {
    const checked = await step.do("Observe original close ledger " + number, async () => {
      const observedAt = Date.now();
      if (observedAt >= cutoff) return { observedAt, expired: true };
      try {
        const ledger = await findClose(env, day);
        return { observedAt, ledger, existing: ledger ? await findPublished(env, day) : null };
      } catch (error) {
        if (error instanceof GitHubReadError && error.temporary) return { observedAt };
        throw error;
      }
    });
    if (checked.ledger) return checked;
    if (checked.expired) break;
    const interval = checked.observedAt < scheduledTime + CLOSE_WINDOW ? 2 * MINUTE : 15 * MINUTE;
    await step.sleep("Wait for original close ledger " + number, Math.min(cutoff - checked.observedAt, interval));
  }
  throw nonRetryable("No original close ledger for " + day + " in the publication window");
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
  const { ledger, existing } = await waitForLedger(step, env, day, scheduledTime, readback, nonRetryable);
  const productionCutoff = scheduledTime + (readback ? CLOSE_WINDOW : PRODUCER_WINDOW);
  const initial = { existing };
  if (readback && !existing) throw nonRetryable("Readback acceptance requires today's previously published NAV");
  if (initial.existing && !readback) return { day, ledger, ...initial, result: "already_published" };

  const dispatch = reconcileRun
    ? await step.do("Attach to the existing acceptance run", readPolicy, async () => {
      const original = await findNavRun(env, day, ledger, true);
      if (original?.id !== reconcileRun) throw nonRetryable("Existing acceptance run identity changed");
      return { request: "existing", run: reconcileRun };
    })
    : await boundedWrite(step, "Submit or attach to original producer",
      writePolicy, productionCutoff, () => requestNav(env, day, ledger, readback));
  if (didNotWrite(dispatch)) {
    throw nonRetryable("Dispatch did not reach GitHub for " + day + ": " + dispatch.request);
  }
  let retryAttempt = 0;
  let recovery = null;
  let pending = null;
  for (let poll = 0; poll < 155; poll += 1) {
    const state = await step.do("Observe original producer " + poll, readPolicy, async () => {
      const observedAt = Date.now();
      if (observedAt >= productionCutoff) return { observedAt, result: "expired" };
      let published, run;
      try {
        published = await findPublished(env, day);
        if (!readback && published) return { observedAt, result: "published", published };
        run = await findNavRun(env, day, ledger, readback, fetch, dispatch.run);
      } catch (error) {
        if (error instanceof GitHubReadError && error.temporary) return { observedAt, result: "observe" };
        throw error;
      }
      if (!run) return { observedAt, result: "waiting_for_dispatch" };
      if (readback && run.status === "completed" && run.conclusion === "success") {
        if (!published || published.nav_artifact !== initial.existing.nav_artifact ||
            published.digest !== initial.existing.digest) throw nonRetryable("Original NAV changed during readback");
        const client = api(env, ALLOCATION, fetch);
        const steps = await jobSteps(client, run, "publish");
        const gate = steps.find((step) => step.name === "Validate the original close before restoring the account engine");
        if (run.run_attempt < 2 || gate?.conclusion !== "success" || steps.some((step) => [MODEL, FINAL].includes(step.name) &&
            step.conclusion !== "skipped")) throw nonRetryable("Readback unexpectedly entered account production");
        return { observedAt, result: "readback_after_interruption", published, readback_run: run.id, readback_attempt: run.run_attempt };
      }
      let decision;
      try {
        decision = await retryDecision(env, day, run);
      } catch (error) {
        if (error instanceof GitHubReadError && error.temporary) return { observedAt, result: "observe" };
        throw error;
      }
      const updatedAt = Date.parse(run.updated_at);
      return { observedAt, ...decision, run: { id: run.id, run_attempt: run.run_attempt },
        settledAt: Number.isFinite(updatedAt) ? updatedAt : observedAt };
    });
    if (["published", "readback_after_interruption"].includes(state.result)) {
      return { day, ledger, ...initial, dispatch, ...state };
    }
    if (state.result === "expired") break;
    pending = state;
    if (["blocked", "blocked_unsealed_account", "attempt_limit"].includes(state.result)) {
      throw nonRetryable("Original IC/IM date " + day + " remains pending: " + state.result + " on run " + state.run.id);
    }
    if (state.result.startsWith("retry_") && state.run.run_attempt > retryAttempt) {
      retryAttempt = state.run.run_attempt;
      const next = Math.max(state.observedAt, state.settledAt + 45000);
      if (next >= productionCutoff) break;
      if (next > state.observedAt) await step.sleep("Let GitHub settle attempt " + retryAttempt, next - state.observedAt);
      recovery = await boundedWrite(step, "Continue original producer attempt " + retryAttempt,
        writePolicy, productionCutoff, () => rerunNav(env, state.run));
    }
    const interval = readback ? 15000 : (state.observedAt < scheduledTime + CLOSE_WINDOW ? 2 : 15) * MINUTE;
    await step.sleep("Wait for exact NAV and attempt " + poll, Math.min(productionCutoff - state.observedAt, interval));
  }
  const preceding = pending?.result === "wait_predecessor" ? "; waiting for checkpoint " + pending.previousDay : "";
  throw nonRetryable("No verified IC/IM publication for " + day + "; dispatch: " + dispatch.request + preceding +
    (recovery ? "; last recovery: " + recovery.request : ""));
}
