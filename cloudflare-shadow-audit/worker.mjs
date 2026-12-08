import { WorkflowEntrypoint } from "cloudflare:workers";
import { NonRetryableError } from "cloudflare:workflows";
import { matchingDispatches, runnerObservation } from "./dispatch_contract.mjs";

const API = "https://api.github.com/repos/liuruojiang/codex-daily-automation-probe/actions";
const REF = "codex/cloudflare-independence-probe-20261208";
const DEADLINE = 35_000;

async function github(token, suffix, options = {}) {
  return fetch(API + suffix, {
    ...options,
    headers: {
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2026-03-10",
      "User-Agent": "Cloudflare-Isolated-Shadow",
      Authorization: `Bearer ${token}`,
      ...(options.body ? {"Content-Type": "application/json"} : {}),
    },
    signal: AbortSignal.timeout(7000),
  });
}

export class IndependentClock extends WorkflowEntrypoint {
  async run(event, step) {
    const {mode, release} = event.payload || {};
    const target = Date.parse(release);
    const runKey = event.instanceId;
    if (!["automatic_probe", "admission_delay"].includes(mode) ||
        !/^cf-shadow-20261208-(ready|delayed)$/.test(runKey) ||
        (mode === "automatic_probe") !== runKey.endsWith("-ready") ||
        !Number.isFinite(target) || !release.startsWith("2026-12-08T") ||
        target - Date.now() > 300_000 || Date.now() > target + DEADLINE) {
      throw new NonRetryableError("Invalid one-time shadow slot");
    }
    await step.sleepUntil("Wait on the independent Cloudflare clock", new Date(target));
    const cutoff = target + DEADLINE;
    const criteria = {runKey, branch: REF, target, cutoff};
    let dispatch = await step.do("Send one isolated GitHub dispatch", {
      retries: {limit: 0, delay: "1 second"}, timeout: "15 seconds",
    }, async () => {
      const sentAt = new Date().toISOString();
      const base = {mode, runKey, release, sentAt, source: "cloudflare", productionWrites: false};
      if (Date.now() < target || Date.now() >= cutoff) return {...base, status: "outside_release_window"};
      try {
        const response = await github(this.env.PROBE_ACTIONS_TOKEN, "/workflows/444986598/dispatches", {
          method: "POST",
          body: JSON.stringify({ref: REF, inputs: {observation: mode, dispatch_key: runKey}, return_run_details: true}),
        });
        if (!response.ok) return {...base, status: response.status >= 500 ? "dispatch_outcome_unknown" :
          "github_http_error", http: response.status};
        const acceptedAt = new Date().toISOString();
        const result = response.status === 200 ? await response.json() : {};
        return Number.isSafeInteger(result.workflow_run_id) && result.workflow_run_id > 0
          ? {...base, status: "accepted", http: response.status, acceptedAt, runId: result.workflow_run_id}
          : {...base, status: "accepted_without_run_identity", acceptedAt, http: response.status};
      } catch {
        return {...base, status: "dispatch_outcome_unknown"};
      }
    });
    if (!["accepted", "accepted_without_run_identity", "dispatch_outcome_unknown"].includes(dispatch.status)) return dispatch;

    for (let check = 0; check < 6; check++) {
      if (check && Date.now() < cutoff) await step.sleep(`Wait before executor check ${check}`,
                                                        Math.min(7000, cutoff - Date.now()));
      if (!dispatch.runId) {
        const reconciliation = await step.do(`Reconcile dispatch without posting again ${check}`, {
          retries: {limit: 0, delay: "1 second"}, timeout: "10 seconds",
        }, async () => {
          try {
            const params = new URLSearchParams({branch: REF, event: "workflow_dispatch",
              created: ">=" + release, per_page: "100"});
            const reply = await github(this.env.PROBE_ACTIONS_TOKEN, "/workflows/444986598/runs?" + params);
            if (!reply.ok) return {http: reply.status, matches: []};
            const payload = await reply.json();
            const matches = matchingDispatches(payload.workflow_runs, criteria);
            return {http: 200, matches, truncated: payload.total_count > payload.workflow_runs.length};
          } catch {
            return {http: null, matches: []};
          }
        });
        if (reconciliation.truncated || reconciliation.matches.length > 1) {
          return {...dispatch, status: "ambiguous_dispatch", reconciliation};
        }
        if (reconciliation.matches.length === 1) {
          const run = reconciliation.matches[0];
          dispatch = {...dispatch, status: "accepted", reconciled: true,
                      runId: run.id, acceptedAt: run.createdAt};
        } else if (Date.now() >= cutoff || check === 5) {
          return {...dispatch, status: "dispatch_unresolved", reconciliation};
        } else {
          continue;
        }
      }
      const observation = await step.do(`Read executor status ${check}`, {
        retries: {limit: 0, delay: "1 second"}, timeout: "10 seconds",
      }, async () => {
        const now = new Date().toISOString();
        try {
          const response = await github(this.env.PROBE_ACTIONS_TOKEN, `/runs/${dispatch.runId}/jobs`);
          if (!response.ok) return {now, http: response.status};
          const {jobs} = await response.json();
          const selected = jobs.filter(j => j.name === "Isolated receiver");
          return {now, http: 200, ...runnerObservation(selected, criteria)};
        } catch {
          return {now, http: null};
        }
      });
      const record = {...dispatch, observation, cutoff: new Date(cutoff).toISOString()};
      if (observation.verdict && observation.verdict !== "waiting") return {...record, status: observation.verdict};
      if (check === 5 || Date.now() >= cutoff) {
        return {...record, status: observation.http === 200 ? "accepted_runner_not_seen" : "runner_status_unavailable"};
      }
    }
  }
}

export default {fetch() { return new Response(null, {status: 404}); }};
