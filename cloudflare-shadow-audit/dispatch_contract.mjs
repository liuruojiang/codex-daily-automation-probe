// One accepted request, one exact receiver, and separate executor evidence.
export function matchingDispatches(runs, {runKey, branch, target, cutoff}) {
  return runs.filter(r => Number.isSafeInteger(r.id) && r.id > 0 &&
    r.event === "workflow_dispatch" && r.head_branch === branch && r.run_attempt === 1 &&
    r.actor?.login === "github-actions[bot]" && r.triggering_actor?.login === "github-actions[bot]" &&
    r.display_title === `Cloudflare shadow receiver (${runKey})` &&
    target <= Date.parse(r.created_at) && Date.parse(r.created_at) <= cutoff)
    .map(r => ({id: r.id, createdAt: r.created_at}));
}

export function runnerObservation(jobs, {target, cutoff}) {
  if (jobs.length > 1) return {verdict: "ambiguous_receiver"};
  if (!jobs.length) return {verdict: "waiting"};
  const job = jobs[0];
  const facts = {jobStatus: job.status, runner: Number.isSafeInteger(job.runner_id) && job.runner_id > 0,
                 startedAt: job.started_at ?? null, conclusion: job.conclusion ?? null};
  if (facts.jobStatus === "completed" && facts.conclusion !== "success") {
    return {...facts, verdict: "receiver_failed"};
  }
  if (!facts.runner || !["completed", "in_progress"].includes(facts.jobStatus)) {
    return {...facts, verdict: "waiting"};
  }
  const start = Date.parse(facts.startedAt);
  const verdict = !Number.isFinite(start) || start < target ? "receiver_clock_invalid" :
                  start <= cutoff ? "runner_admitted" : "runner_admitted_late";
  return {...facts, verdict};
}
