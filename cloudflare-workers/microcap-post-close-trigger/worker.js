// Only the sealed decision crosses into the existing member report workflow.
export async function openingInput(repo, headers, session, request=fetch) {
  const api="https://api.github.com/repos/"+repo+"/actions/";
  async function read(suffix) {
    const r=await request(api+suffix,{headers,redirect:"manual",signal:AbortSignal.timeout(9000)});
    if (r.status!==200) throw Error("decision lookup failed");
    return r.json();
  }
  const name="micro-open-"+session;
  const list=await read("artifacts?name="+name+"&per_page=3");
  if (list.total_count===0) return "";
  const a=list.artifacts[0];
  if (list.total_count!==1 || a.name!==name || a.expired || a.size_in_bytes>16000) throw Error("ambiguous decision");
  const run=await read("runs/"+a.workflow_run.id);
  if (run.id!==a.workflow_run.id || run.path!==".github/workflows/microcap-open.yml" ||
      run.event!=="schedule" || run.head_branch!=="main" || run.conclusion!=="success" ||
      run.head_sha!==a.workflow_run.head_sha) throw Error("decision origin");
  const link=await request(api+"artifacts/"+a.id+"/zip",{headers,redirect:"manual",signal:AbortSignal.timeout(9000)});
  if (link.status!==302) throw Error("no archive redirect");
  const url=new URL(link.headers.get("location"));
  if (url.protocol!=="https:" || !/\.(blob\.core\.windows\.net|githubusercontent\.com|actions\.githubusercontent\.com)$/.test(url.hostname)) throw Error("unexpected artifact host");
  const r=await request(url,{redirect:"error",signal:AbortSignal.timeout(12000)});
  if (!r.ok) throw Error("archive read failed");
  const data=new Uint8Array(await r.arrayBuffer());
  const hash=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",data)),x=>x.toString(16).padStart(2,"0")).join("");
  if (data.length!==a.size_in_bytes || a.digest!=="sha256:"+hash) throw Error("artifact identity");
  const u=new DataView(data.buffer), end=data.length-22;
  const n=i=>u.getUint16(i,true), m=i=>u.getUint32(i,true);
  const directory=m(end+16), start=30+n(26)+n(28), size=m(directory+20);
  const text=new TextDecoder();
  if (m(0)!==0x04034b50 || m(end)!==0x06054b50 || n(end+10)!==1 ||
      m(directory)!==0x02014b50 || m(directory+24)>12000 || start+size>directory ||
      text.decode(data.slice(30,30+n(26)))!=="decision.json") throw Error("invalid single decision");
  const block=data.slice(start,start+size);
  const bytes=n(8)===0 ? block : n(8)===8 ? new Uint8Array(await new Response(new Blob([block]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).arrayBuffer()) : null;
  if (!bytes || bytes.length!==m(directory+24)) throw Error("invalid decision codec");
  const packet=JSON.parse(text.decode(bytes));
  if (!Number.isFinite(Date.parse(packet.decision.day)) || !Number.isFinite(Date.parse(a.created_at)) || packet.decision.next_session!==session || (packet.decision.state==="READY" &&
      Date.parse(a.created_at)>Date.parse(packet.decision.day+"T23:00:00+08:00"))) throw Error("late or misdated decision");
  return JSON.stringify({...packet,artifact:a.id,archive:hash,run:run.id});
}



const REPOSITORY = "liuruojiang/codex-daily-automation-probe";
const ASHARE_REPOSITORY = "liuruojiang/multi-asset-allocation";
const SUBA_WORKFLOW = "a-share-suba-close.yml";
const PORTFOLIO_WORKFLOW = "a-share-portfolio-close.yml";
const PRIVATE_SOURCE_WORKFLOW = "microcap-source-checkpoint.yml";
const QUANT_WATCH_WORKFLOW = "quant-cutover-watch.yml";
const LEGACY_SUBA_CRON = "30 9,10 * * MON-FRI";
const ASHARE_CRON = "30,40,50 9,10,11,12,13 * * MON-FRI";
const PREVIOUS_LATE_ASHARE_CRON = "30,50 9,10,11,12,13 * * MON-FRI";
const REBALANCE_AND_LATE_PORTFOLIO_CRON = "10 7,14 * * MON-FRI";
const VALUATION_ASHARE_CRON = "30,50 9,10,11,12 * * MON-FRI";
const PREVIOUS_ASHARE_CRON = "30,50 9,10,12 * * MON-FRI";
const EXISTING_CHINA_CLOSES_CRON = "0 8,12 * * MON-FRI";
const ETF_WORKFLOW = "etf-allocation-digest.yml";
const WORKFLOWS_BY_CRON = {
  "0 8 * * MON-FRI": ["microcap-realtime-digest.yml"],
  "0 12 * * MON-FRI": ["ic-im-v1-4-daily-digest.yml"],
  "30 23 * * *": [ETF_WORKFLOW],
  "0 1 * * *": ["ai-hot-digest.yml"],
};
const INPUTS_BY_WORKFLOW = {
  "microcap-realtime-digest.yml": { correction: false, external_schedule: true, publication_mode: "close_confirmed" },
  "ic-im-v1-4-daily-digest.yml": { correction: false, external_schedule: true, publication_mode: "close_confirmed" },
  [ETF_WORKFLOW]: { send_email: true },
  "ai-hot-digest.yml": { send_email: true },
  "microcap-member-daily.yml": { validation_only: false, external_schedule: true, publication_mode: "close_confirmed" },
};
const MAX_ATTEMPTS = 3;
const RETRYABLE_STATUS = new Set([408, 429, 500, 502, 503, 504]);
const ICIM_WORKFLOW = "ic-im-v1-4-daily-digest.yml";
const ICIM_CLOUD_WORKFLOW = "ic-im-v1-4-delivery-readiness.yml";
const QUANT_CLOUD_CRON = "0,5,10,15,20,25,40,45,55 1,2,3,6,7,12,13,14 * * MON-FRI";
const QUANT_CLOUD_SLOTS = Object.freeze({
  "01:00": "source_prepare", "02:00": "prepare", "03:00": "1100", "03:40": "1140", "06:10": "intraday",
  "12:55": "2055", "14:20": "2220",
});
const QUANT_WATCH_MORNING = Object.freeze({
  "01:25": "01:25", "01:55": "01:55", "02:25": "02:25", "02:55": "02:55",
  "03:25": "03:25", "03:55": "03:55",
});
const QUANT_WATCH_CLOSE = Object.freeze({
  "06:25": "06:25", "06:55": "06:55", "07:25": "07:25", "08:00": "08:20",
  "11:50": "12:12", "12:25": "12:25", "12:45": "12:45", "13:25": "13:25",
  "14:25": "14:25", "14:45": "14:45", "14:55": "14:55",
});
const LEGULEGU_SHADOW_WORKFLOW = "icim-legulegu-shadow.yml";
const LEGULEGU_DAILY_WORKFLOW = "icim-legulegu-daily.yml";

const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

function dispatchKey(workflow, inputs, scheduledTime) {
  if (workflow === ETF_WORKFLOW) {
    const beijing = new Date(scheduledTime + 8 * 60 * 60 * 1000);
    return `etf-${beijing.toISOString().slice(0, 10)}`;
  }
  if ([SUBA_WORKFLOW, PORTFOLIO_WORKFLOW, PRIVATE_SOURCE_WORKFLOW].includes(workflow)) {
    // All A-share close slots share the same UTC and Beijing calendar date.
    return new Date(scheduledTime).toISOString().slice(0, 10);
  }
  const day = new Date(scheduledTime).toISOString().slice(0, 10);
  if (workflow === "microcap-member-maintenance.yml" && inputs.task === "source_prepare") {
    return `microcap-source-prepare-${day}`;
  }
  if (workflow === ICIM_CLOUD_WORKFLOW) return `icim-${inputs.cloud_phase}-${day}`;
  if (workflow === "microcap-member-daily.yml") {
    if (inputs.cloud_prepare) return `microcap-prepare-${day}`;
    if (inputs.publication_mode === "realtime") return `microcap-intraday-${day}`;
  }
  if (workflow === ICIM_WORKFLOW) {
    if (inputs.preopen === true) {
      return `icim-preopen-${new Date(scheduledTime).toISOString().slice(0, 10)}`;
    }
    // This cron is 12:00 UTC, so UTC and Beijing have the same calendar date.
    return `icim-close-${new Date(scheduledTime).toISOString().slice(0, 10)}`;
  }
  if (!["microcap-member-daily.yml", "microcap-member-maintenance.yml"].includes(workflow)) return null;
  const stamp = new Date(scheduledTime).toISOString().replace(/[-:.]/g, "");
  return `microcap-${inputs.task ?? "daily"}-${stamp}`;
}

function githubTarget(env, workflow) {
  const ashare = [SUBA_WORKFLOW, PORTFOLIO_WORKFLOW, PRIVATE_SOURCE_WORKFLOW, QUANT_WATCH_WORKFLOW].includes(workflow);
  const token = ashare ? env.ASHARE_GITHUB_TOKEN : env.GITHUB_TOKEN;
  if (!token) throw new Error(`Missing ${ashare ? "ASHARE_GITHUB_TOKEN" : "GITHUB_TOKEN"} secret`);
  return {
    repo: ashare ? ASHARE_REPOSITORY : REPOSITORY,
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "User-Agent": "cloudflare-worker-china-digest-trigger",
      "X-GitHub-Api-Version": "2026-03-10",
    },
  };
}

async function reconcileDispatch(env, workflow, key, scheduledTime, inputs) {
  if (!key) return false;
  // A POST can be accepted before its response is lost. Reads are safe to
  // retry; another dispatch is not. Match the exact title and workflow slot.
  const since = new Date(scheduledTime - 60000).toISOString();
  const { repo, headers } = githubTarget(env, workflow);
  const displayTitle = workflow === ETF_WORKFLOW ? `etf-dispatch:${key}`
    : workflow === SUBA_WORKFLOW ? `Sub-A same-session recovery ${key}`
    : workflow === PORTFOLIO_WORKFLOW && inputs.deliver_suba ? `Sub-A mail delivery ${key}`
    : workflow === PORTFOLIO_WORKFLOW && inputs.readback_closeout ? `Microcap and ICIM closeout ${key} ${inputs.readback_slot}`
    : workflow === PRIVATE_SOURCE_WORKFLOW ? `Microcap private source source_prepare ${key}`
    : workflow === ICIM_CLOUD_WORKFLOW ? `icim-cloud-dispatch:${key}`
    : workflow === PORTFOLIO_WORKFLOW ? `A-share portfolio delivery ${key}`
    : `${workflow === ICIM_WORKFLOW ? "icim" : "microcap"}-dispatch:${key}`;
  const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflow}/runs?event=workflow_dispatch&branch=main&per_page=100&created=${encodeURIComponent(">=" + since)}`;
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    try {
      const response = await fetch(url, {
        signal: AbortSignal.timeout(15000),
        headers,
      });
      if (response.ok) {
        const payload = await response.json();
        if (Array.isArray(payload.workflow_runs) && payload.workflow_runs.some((run) =>
          run.display_title === displayTitle && run.head_branch === "main" &&
          run.event === "workflow_dispatch" &&
          run.path === `.github/workflows/${workflow}` &&
          Number.isFinite(Date.parse(run.created_at)) && Date.parse(run.created_at) >= scheduledTime - 60000 &&
          run.repository?.full_name === repo)) {
          console.log(`${workflow}: accepted dispatch recovered by exact scheduled slot`);
          return true;
        }
      } else if ([401, 403, 404, 422].includes(response.status)) {
        break;
      }
    } catch {
      // Only a read is retried. Retain an unknown POST outcome if lookup fails.
    }
    if (attempt < MAX_ATTEMPTS) await sleep(1000 * attempt);
  }
  return false;
}

async function dispatchWorkflow(env, workflow, inputs = INPUTS_BY_WORKFLOW[workflow], scheduledTime) {
  const { repo, headers } = githubTarget(env, workflow);
  const key = dispatchKey(workflow, inputs, scheduledTime);
  if (workflow === SUBA_WORKFLOW) {
    inputs = { validation_only: false, recover_current_session: key };
  } else if (workflow === PORTFOLIO_WORKFLOW) {
    inputs = inputs.readback_closeout
      ? { date: key, readback_closeout: true, readback_slot: inputs.readback_slot }
      : { date: key, [inputs.deliver_suba ? "deliver_suba" : "deliver_portfolio"]: true };
  } else if (workflow === PRIVATE_SOURCE_WORKFLOW) {
    inputs = { session: key, mode: "source_prepare" };
  } else if (key) {
    inputs = { ...inputs, dispatch_key: key };
  }
  if (workflow==="microcap-member-daily.yml" && env.MICROCAP_BIWEEKLY_OPEN==="true" && !inputs.cloud_prepare) {
    const t=githubTarget(env,PORTFOLIO_WORKFLOW);
    try {
      inputs.opening_packet=await openingInput(t.repo,t.headers,new Date(scheduledTime+28800000).toISOString().slice(0,10));
    } catch {
      inputs.opening_packet="UNAVAILABLE";
      console.warn("No verified opening receipt; preserve existing roster");
    }
  }
  const url = "https://api.github.com/repos/"+repo+"/actions/workflows/"+workflow+"/dispatches";
  let lastError;
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    let response;
    try {
      response = await fetch(url, {
        method: "POST",
        signal: AbortSignal.timeout(30000),
        headers: { ...headers, "Content-Type": "application/json" },
        body: JSON.stringify({
          ref: "main",
          inputs,
        }),
      });
    } catch (error) {
      if (await reconcileDispatch(env, workflow, key, scheduledTime, inputs)) return;
      throw new Error(`${workflow}: dispatch acceptance unknown after connection failure; no repeat POST; reconcile the scheduled slot`);
    }
    if (response.ok) {
      console.log(`${workflow}: GitHub dispatch accepted (${response.status})`);
      return;
    }
    let detail;
    try {
      detail = (await response.text()).slice(0, 500);
    } catch {
      detail = "response body unavailable";
    }
    lastError = new Error(`${workflow}: GitHub dispatch failed (${response.status}): ${detail}`);
    if (key && (response.status === 408 || response.status >= 500)) {
      if (await reconcileDispatch(env, workflow, key, scheduledTime, inputs)) return;
      throw new Error(`${workflow}: dispatch acceptance unknown (${response.status}); no repeat POST; reconcile the scheduled slot`);
    }
    // Classify outside the connection catch: a permanent HTTP error must
    // not be converted into another dispatch, even if reading its body fails.
    if (!RETRYABLE_STATUS.has(response.status)) throw lastError;
    if (attempt < MAX_ATTEMPTS) await sleep(1000 * attempt);
  }
  throw lastError ?? new Error(`${workflow}: GitHub dispatch failed`);
}

async function checkSubaMail(env, day, actions, headers, scheduledTime) {
  // A bounded positive lookup avoids unnecessary runs. If it cannot establish
  // delivery, GitHub checks the exact report identity and unresolved send intent.
  try {
    const artifacts = await fetch(`${actions}/artifacts?per_page=100`, {
      headers, signal: AbortSignal.timeout(15000),
    });
    if (artifacts.ok) {
      const payload = await artifacts.json();
      const prefix = `a-share-suba-${day}-`;
      const receipt = (payload.artifacts || []).find((row) => row.expired === false
        && row.name.startsWith(prefix) && /^[0-9a-f]{40}-smtp-accepted$/.test(row.name.slice(prefix.length))
        && row.workflow_run?.head_branch === "main"
        && Number.isInteger(row.workflow_run.repository_id)
        && row.workflow_run.repository_id === row.workflow_run.head_repository_id);
      if (receipt) {
        const origin = await fetch(`${actions}/runs/${receipt.workflow_run.id}`, {
          headers, signal: AbortSignal.timeout(15000),
        });
        if (origin.ok) {
          const run = await origin.json();
          if (run.status === "completed" && run.conclusion === "success" && run.head_branch === "main"
              && run.path?.split("@", 1)[0] === `.github/workflows/${PORTFOLIO_WORKFLOW}`
              && run.repository?.full_name === ASHARE_REPOSITORY) {
            console.log(`Sub-A ${day}: SMTP acceptance already archived`);
            return;
          }
        }
      }
    }
  } catch {
    console.log(`Sub-A ${day}: SMTP summary unavailable; use the authoritative GitHub receipt check`);
  }
  return dispatchWorkflow(env, PORTFOLIO_WORKFLOW, { deliver_suba: true }, scheduledTime);
}

async function dispatchSuba(env, scheduledTime) {
  const day = dispatchKey(SUBA_WORKFLOW, {}, scheduledTime);
  const { repo, headers } = githubTarget(env, SUBA_WORKFLOW);
  const actions = `https://api.github.com/repos/${repo}/actions`;
  const response = await fetch(`${actions}/artifacts?name=a-suba-close-${day}&per_page=100`, {
    headers, signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) throw new Error(`Sub-A archive lookup failed (${response.status})`);
  const payload = await response.json();
  if (!Array.isArray(payload.artifacts) || payload.total_count !== payload.artifacts.length) {
    throw new Error("Sub-A archive listing is incomplete");
  }
  const archive = payload.artifacts.find((row) => row.name === `a-suba-close-${day}` && row.expired === false);
  if (archive) {
    const source = await fetch(`${actions}/runs/${archive.workflow_run.id}`, {
      headers, signal: AbortSignal.timeout(15000),
    });
    if (!source.ok) throw new Error(`Sub-A archive run lookup failed (${source.status})`);
    const run = await source.json();
    if (run.status === "completed" && run.conclusion === "success"
        && new Date(scheduledTime).getUTCHours() === 10) {
      return checkSubaMail(env, day, actions, headers, scheduledTime);
    }
    // Preserve GitHub's recovery path after a failed archive readback.
    if (run.status !== "completed" || run.conclusion === "success") {
      console.log(`Sub-A ${day}: production already active or archived`);
      return;
    }
  }
  return dispatchWorkflow(env, SUBA_WORKFLOW, {}, scheduledTime);
}

async function findLeguleguRun(url, headers, title, notBefore, deadline, repo, workflow) {
  const recent = encodeURIComponent(">=" + new Date(notBefore).toISOString());
  const query = url.replace(/\/dispatches$/, "/runs") +
    "?event=workflow_dispatch&branch=main&per_page=100&created=" + recent;

  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    let matches;
    try {
      const response = await fetch(query, { headers, signal: AbortSignal.timeout(12000) });
      if ([401, 403, 404, 422].includes(response.status)) break;
      if (response.ok) {
        const payload = await response.json();
        if (!Array.isArray(payload.workflow_runs) || payload.total_count !== payload.workflow_runs.length) break;
        matches = payload.workflow_runs.filter((run) => {
          const created = Date.parse(run?.created_at);
          return Number.isSafeInteger(run?.id) && run.id > 0 &&
            run.display_title === title && run.head_branch === "main" &&
            run.event === "workflow_dispatch" &&
            run.path === ".github/workflows/" + workflow &&
            run.repository?.full_name === repo &&
            created >= notBefore && created < deadline;
        });
      }
    } catch {
      // Read back only. A lost dispatch response is not grounds for another POST.
    }
    if (matches?.length === 1) return matches[0].id;
    if (matches?.length > 1) break;
    if (attempt < MAX_ATTEMPTS) await sleep(1000 * attempt);
  }
  return null;
}

export async function dispatchLeguleguShadow(env, scheduledTime, releasedAt) {
  return dispatchLegulegu(env, scheduledTime, releasedAt, LEGULEGU_SHADOW_WORKFLOW);
}

export async function dispatchLeguleguDaily(env, scheduledTime, releasedAt) {
  return dispatchLegulegu(env, scheduledTime, releasedAt, LEGULEGU_DAILY_WORKFLOW);
}

async function dispatchLegulegu(env, scheduledTime, releasedAt, workflow) {
  const requestTime = Date.parse(releasedAt);
  const deadline = scheduledTime + 20 * 60 * 1000;
  if (!Number.isFinite(requestTime) || requestTime < scheduledTime || requestTime >= deadline) {
    throw new Error("Legulegu shadow dispatch time is outside its window");
  }
  const date = new Date(scheduledTime).toISOString().slice(0, 10);
  const shadow = workflow === LEGULEGU_SHADOW_WORKFLOW;
  const key = shadow ? "icim-legulegu-shadow-" + date.replaceAll("-", "") : "scheduled-" + date;
  const prefix = shadow ? "icim-legulegu-shadow" : "icim-legulegu-daily";
  const title = prefix + ":" + key + ":" + releasedAt;
  const { headers, repo } = githubTarget(env, workflow);
  const url = "https://api.github.com/repos/" + repo + "/actions/workflows/" + workflow + "/dispatches";
  let response;
  try {
    response = await fetch(url, {
      method: "POST",
      signal: AbortSignal.timeout(30000),
      headers: { ...headers, "Content-Type": "application/json" },
      body: JSON.stringify({ ref: "main", inputs: {
        mode: "scheduled",
        expected_date: date,
        triggered_at: releasedAt,
        dispatch_key: key,
      } }),
    });
  } catch {
    // The request may have been accepted before the response was lost.
  }
  if (response && !response.ok && response.status !== 408 && response.status < 500) {
    throw new Error("Legulegu shadow dispatch rejected by GitHub (" + response.status + ")");
  }
  if (response?.ok && response.status === 200) {
    const payload = await response.json().catch(() => null);
    const runId = payload?.workflow_run_id;
    if (Number.isSafeInteger(runId) && runId > 0) {
      return { github_run_id: runId, acceptance: "response" };
    }
  }
  // GitHub's run creation timestamp may be rounded down to whole seconds.
  const notBefore = Math.max(scheduledTime, Math.floor(requestTime / 1000) * 1000);
  const runId = await findLeguleguRun(url, headers, title, notBefore, deadline, repo, workflow);
  if (runId !== null) return { github_run_id: runId, acceptance: "reconciled" };
  if (shadow && response?.ok) return { github_run_id: null, acceptance: "response" };
  if (shadow) throw new Error("Legulegu shadow dispatch acceptance unknown; no repeat POST");
  throw new Error("Legulegu dispatch has no confirmed GitHub run; no repeat POST");
}

export async function requireLeguleguDailyReceipt(env, runId, date, releasedAt) {
  if (!Number.isSafeInteger(runId) || runId < 1) throw new Error("Missing confirmed valuation run ID");
  const { headers, repo } = githubTarget(env, LEGULEGU_DAILY_WORKFLOW);
  const api = "https://api.github.com/repos/" + repo + "/actions/runs/" + runId;
  const options = { headers, signal: AbortSignal.timeout(12000) };
  const response = await fetch(api, options);
  if (!response.ok) throw new Error("Could not read the valuation run");
  const run = await response.json();
  const created = Date.parse(run.created_at);
  const release = Date.parse(releasedAt);
  const cutoff = Date.parse(date + "T11:50:00Z");
  if (!(created >= Math.floor(release / 1000) * 1000 && created < cutoff) ||
      run.id !== runId || run.repository?.full_name !== repo || run.event !== "workflow_dispatch" ||
      run.head_branch !== "main" || run.path !== ".github/workflows/" + LEGULEGU_DAILY_WORKFLOW ||
      run.display_title !== "icim-legulegu-daily:scheduled-" + date + ":" + releasedAt ||
      run.status !== "completed" || run.conclusion !== "success" || run.run_attempt !== 1) {
    throw new Error("The exact valuation run did not complete successfully");
  }
  const name = "icim-legulegu-publication-" + date;
  const artifacts = await fetch(api + "/artifacts?per_page=100&name=" + encodeURIComponent(name),
    { headers, signal: AbortSignal.timeout(12000) });
  if (!artifacts.ok) throw new Error("Could not read the valuation publication receipt");
  const body = await artifacts.json();
  const rows = body.artifacts;
  if (body.total_count !== 1 || !Array.isArray(rows) || rows.length !== 1 ||
      rows[0].name !== name || rows[0].expired !== false || !Number.isSafeInteger(rows[0].id) ||
      rows[0].id < 1 || !(rows[0].size_in_bytes > 0)) {
    throw new Error("The valuation run has no unique active publication receipt");
  }
  return rows[0].id;
}

async function startDatedWorkflow(binding, id, scheduledTime) {
  try {
    await binding.create({ id, params: { scheduledTime } });
  } catch (error) {
    // The same scheduled event may be delivered again. Never dispatch a second run.
    let status;
    try {
      const existing = await binding.get(id);
      status = (await existing.status()).status;
    } catch {
      throw error;
    }
    if (["queued", "running", "waiting", "complete"].includes(status)) return;
    throw new Error(`Existing workflow instance ${id} has status ${status ?? "unknown"}`, { cause: error });
  }
}

function startLeguleguDaily(env, scheduledTime) {
  const slot = new Date(scheduledTime);
  // All ticks inside the valuation window refer to the original 19:30 Beijing task.
  slot.setUTCHours(11, 30, 0, 0);
  const date = slot.toISOString().slice(0, 10);
  return startDatedWorkflow(env.ICIM_LEGULEGU_DAILY, "icim-legulegu-valuation-" + date, slot.getTime());
}

async function checkLeguleguDaily(env, clock) {
  const day = clock.toISOString().slice(0, 10);
  const instance = await env.ICIM_LEGULEGU_DAILY.get("icim-legulegu-valuation-" + day);
  const { status } = await instance.status();
  if (!["queued", "running", "waiting", "complete"].includes(status)) {
    throw new Error(`Valuation ${day} has no healthy instance at the close of its dispatch window: ${status ?? "unknown"}`);
  }
}

export function closeInstanceId(scheduledTime) {
  return "icim-fix12-close-" + new Date(scheduledTime).toISOString().slice(0, 10);
}

export function icimPreopenSlot(scheduledTime) {
  if (!Number.isSafeInteger(scheduledTime)) return null;
  const clock = new Date(scheduledTime);
  const weekday = clock.getUTCDay();
  if (!(weekday >= 1 && weekday <= 5) || clock.getUTCHours() !== 1 ||
      ![0, 5, 20].includes(clock.getUTCMinutes())) return null;
  const day = clock.toISOString().slice(0, 10);
  clock.setUTCMinutes(0, 0, 0);
  return { day, id: "icim-preopen-" + day, scheduledTime: clock.getTime() };
}

function requireIcimPreopenWindow(env, slot, now) {
  if (env.ICIM_PREOPEN_OWNER !== "cloud" || now < slot.scheduledTime ||
      now >= slot.scheduledTime + 30 * 60_000) throw new Error("IC/IM preopen owner or window differs");
}

export async function findIcimPreopen(env, slot, now = Date.now()) {
  requireIcimPreopenWindow(env, slot, now);
  const { repo, headers } = githubTarget(env, ICIM_WORKFLOW);
  const url = new URL("https://api.github.com/repos/" + repo + "/actions/workflows/" + ICIM_WORKFLOW + "/runs");
  url.search = new URLSearchParams({ event: "workflow_dispatch", branch: "main", per_page: "100",
    created: ">=" + new Date(slot.scheduledTime - 60_000).toISOString() }).toString();
  const response = await fetch(url, { headers, signal: AbortSignal.timeout(15000) });
  if (!response.ok) throw new Error("Cannot reconcile the original IC/IM preopen dispatch");
  const data = await response.json();
  if (!Array.isArray(data.workflow_runs) || data.total_count !== data.workflow_runs.length) {
    throw new Error("IC/IM preopen run lookup is incomplete");
  }
  const matches = data.workflow_runs.filter(run =>
    run.display_title === "icim-dispatch:" + slot.id && run.head_branch === "main" &&
    run.path === ".github/workflows/" + ICIM_WORKFLOW && run.event === "workflow_dispatch" &&
    run.repository?.full_name === repo && Number.isSafeInteger(run.id) && run.id > 0 &&
    Date.parse(run.created_at) >= slot.scheduledTime - 60_000 &&
    Date.parse(run.created_at) < slot.scheduledTime + 30 * 60_000);
  if (matches.length > 1) throw new Error("Multiple original IC/IM preopen runs require reconciliation");
  return matches.length ? { dispatch_key: slot.id, run_id: matches[0].id, status: "attached" } : null;
}

export async function dispatchIcimPreopen(env, slot, now = Date.now()) {
  requireIcimPreopenWindow(env, slot, now);
  const existing = await findIcimPreopen(env, slot, now);
  if (existing) return existing;
  await dispatchWorkflow(env, ICIM_WORKFLOW, { preopen: true }, slot.scheduledTime);
  return { dispatch_key: slot.id, status: "accepted" };
}

function startIcimNav(env, scheduledTime) {
  const slot = new Date(scheduledTime);
  slot.setUTCHours(12, 0, 0, 0);
  const original = slot.getTime();
  return startDatedWorkflow(env.ICIM_FIX12_NAV, closeInstanceId(original), original);
}

export function quantCloudSlot(scheduledTime) {
  if (!Number.isSafeInteger(scheduledTime)) return null;
  const clock = new Date(scheduledTime);
  if (!Number.isFinite(clock.getTime())) return null;
  const clockText = clock.toISOString();
  const phase = QUANT_CLOUD_SLOTS[clockText.slice(11, 16)];
  if (!phase || clock.getUTCDay() === 0 || clock.getUTCDay() === 6) return null;
  const day = clockText.slice(0, 10);
  return { day, phase, id: `quant-cloud-${phase}-${day}` };
}

export function quantCloudRequests(phase, env) {
  if (phase === "source_prepare" && env.MICROCAP_BIWEEKLY_OPEN!=="true" && env.MICROCAP_CLOUD_SOURCE_ENABLED === "true") {
    return [[PRIVATE_SOURCE_WORKFLOW, {}]];
  }
  if (phase === "prepare" || phase === "intraday") {
    const preparing = phase === "prepare";
    const requests = [];
    if ((preparing ? env.MICROCAP_CLOUD_PREPARE_ENABLED : env.MICROCAP_CLOUD_INTRADAY_ENABLED) === "true") {
      requests.push(["microcap-member-daily.yml", preparing
        ? { validation_only: true, cloud_prepare: true }
        : { validation_only: true, publication_mode: "realtime" }]);
    }
    if ((preparing ? env.ICIM_CLOUD_PREPARE_ENABLED : env.ICIM_CLOUD_INTRADAY_ENABLED) === "true") {
      requests.push([ICIM_CLOUD_WORKFLOW, { cloud_phase: phase }]);
    }
    return requests;
  }
  if (["1100", "1140", "2055", "2220"].includes(phase) && env.MICROCAP_CLOUD_CLOSEOUT_ENABLED === "true") {
    return [[PORTFOLIO_WORKFLOW, { readback_closeout: true, readback_slot: phase }]];
  }
  return [];
}

export function quantReadOnlyRepairSlot(stamp) {
  if (!Number.isSafeInteger(stamp)) return null;
  const clock = new Date(stamp);
  if (clock.getUTCDay() < 1 || clock.getUTCDay() > 5) return null;
  const day = clock.toISOString().slice(0, 10);
  const minute = clock.toISOString().slice(11, 16);
  if (minute === "02:15" || minute === "06:25") {
    const phase = minute === "02:15" ? "prepare" : "intraday";
    const original = Date.parse(day + (phase === "prepare" ? "T02:00:00Z" : "T06:10:00Z"));
    return { phase, original, id: `quant-cloud-verify-${phase}-${day}` };
  }
  return null;
}

export async function repairQuantReadOnly(env, workflow, inputs, slot, now = Date.now()) {
  const allowed = quantCloudRequests(slot.phase, env).some(([name, accepted]) =>
    name === workflow && Object.keys(accepted).length === Object.keys(inputs).length &&
    Object.entries(accepted).every(([key, value]) => inputs[key] === value));
  if (!allowed || !["microcap-member-daily.yml", ICIM_CLOUD_WORKFLOW].includes(workflow) ||
      now < slot.original + 13 * 60_000 || now >= slot.original + 35 * 60_000) {
    throw new Error("Original no-send recovery window or route differs");
  }
  const key = dispatchKey(workflow, inputs, slot.original);
  const { repo, headers } = githubTarget(env, workflow);
  const api = `https://api.github.com/repos/${repo}/actions`;
  const query = new URLSearchParams({ event: "workflow_dispatch", branch: "main", per_page: "100",
    created: ">=" + new Date(slot.original - 60_000).toISOString() });
  const read = async (url) => {
    const response = await fetch(url, { headers, signal: AbortSignal.timeout(12000) });
    if (!response.ok) throw new Error("Original cloud operation could not be read");
    return response.json();
  };
  const data = await read(`${api}/workflows/${workflow}/runs?${query}`);
  if (!Array.isArray(data.workflow_runs) || data.total_count !== data.workflow_runs.length) {
    throw new Error("Original no-send run lookup is incomplete");
  }
  const title = (workflow === ICIM_CLOUD_WORKFLOW ? "icim-cloud-dispatch:" : "microcap-dispatch:") + key;
  const matches = data.workflow_runs.filter(run => run.display_title === title);
  if (matches.length > 1) throw new Error("Ambiguous original no-send run");
  if (matches.length === 0) {
    await dispatchWorkflow(env, workflow, inputs, slot.original);
    return { key, status: "requested_missing_original_once" };
  }
  const [run] = matches;
  if (run.event !== "workflow_dispatch" || run.path !== ".github/workflows/" + workflow ||
      run.repository?.full_name !== repo || run.head_branch !== "main" || !Number.isSafeInteger(run.id) || run.id < 1 ||
      !(Date.parse(run.created_at) >= slot.original - 60_000)) {
    throw new Error("The matched run differs from the original dated dispatch");
  }
  const result = { key, run_id: run.id, original_status: run.status, conclusion: run.conclusion };
  if (run.status !== "completed" || !["startup_failure", "timed_out"].includes(run.conclusion) || run.run_attempt !== 1) {
    return { ...result, status: "attached_existing_run" };
  }
  const artifacts = await read(`${api}/runs/${run.id}/artifacts?per_page=1`);
  if (artifacts.total_count !== 0) return { ...result, status: "preserve_existing_receipt" };
  const current = await read(`${api}/runs/${run.id}`);
  if (current.run_attempt !== 1 || current.status !== "completed" || current.conclusion !== run.conclusion) {
    return { ...result, status: "original_already_changed" };
  }
  const response = await fetch(`${api}/runs/${run.id}/rerun-failed-jobs`, {
    method: "POST", headers, signal: AbortSignal.timeout(20000),
  });
  if (!response.ok) throw new Error("Retry was not confirmed. Reconcile the original run before repeating");
  return { ...result, status: "requested_original_failed_job_once" };
}

export function dispatchQuantCloudSlot(env, workflow, inputs, scheduledTime) {
  if (!quantCloudSlot(scheduledTime)) throw new Error("Invalid original quant cloud slot");
  return dispatchWorkflow(env, workflow, inputs, scheduledTime);
}

export function quantCutoverAuditSlot(stamp) {
  if (!Number.isSafeInteger(stamp)) return null;
  const when = new Date(stamp);
  if (!Number.isFinite(when.valueOf())) return null;
  const [day, clock] = when.toISOString().split("T");
  if (day !== "2026-12-10" && day !== "2026-12-11") return null;
  const tick = clock.slice(0, 5);
  const actual = day === "2026-12-11" && tick === "03:55" ? "04:15"
    : QUANT_WATCH_MORNING[tick] ?? (day === "2026-12-10" ? QUANT_WATCH_CLOSE[tick] : undefined);
  if (!actual) return null;
  return { id: `quant-cutover-audit-${day}-${actual.replace(":", "")}`, due: Date.parse(`${day}T${actual}:00Z`) };
}

export async function runQuantCutoverAudit(env, slot, now = Date.now()) {
  if (now < slot.due || now >= slot.due + 10 * 60_000) {
    throw new Error("Cutover audit fallback is outside its original slot");
  }
  const { repo, headers } = githubTarget(env, QUANT_WATCH_WORKFLOW);
  const api = `https://api.github.com/repos/${repo}/actions/workflows/${QUANT_WATCH_WORKFLOW}`;
  const start = slot.due - 8 * 60_000;
  const query = new URLSearchParams({ branch: "main", per_page: "100", created: ">=" + new Date(start).toISOString() });
  const find = async () => {
    const response = await fetch(`${api}/runs?${query}`, { headers, signal: AbortSignal.timeout(15000) });
    if (!response.ok) throw new Error("Original cloud audit could not be checked");
    const data = await response.json();
    if (!Array.isArray(data.workflow_runs) || data.total_count !== data.workflow_runs.length) {
      throw new Error("Original cloud audit lookup is incomplete");
    }
    return data.workflow_runs.find(run =>
      ((run.display_title === "Quant cloud cutover watch live" && run.event === "workflow_dispatch") ||
       (run.display_title === "Quant cloud cutover watch scheduled" && run.event === "schedule")) &&
      run.path === ".github/workflows/" + QUANT_WATCH_WORKFLOW && run.head_branch === "main" &&
      run.repository?.full_name === repo && Number.isSafeInteger(run.id) &&
      Date.parse(run.created_at) >= start &&
      (run.status !== "completed" || run.conclusion === "success"));
  };
  const existing = await find();
  if (existing) return { status: "attached_original_audit", run_id: existing.id };

  const response = await fetch(`${api}/dispatches`, {
    method: "POST", signal: AbortSignal.timeout(20000),
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify({ ref: "main", inputs: { mode: "live" } }),
  }).catch(() => null);
  if (response?.ok) return { status: "requested_original_live_audit" };
  const attached = await find();
  if (attached) return { status: "attached_original_after_uncertain_dispatch", run_id: attached.id };
  throw new Error(`Original cloud audit dispatch not confirmed (${response?.status ?? "connection"}); no repeat POST`);
}

export default {
  async scheduled(controller, env, ctx) {
    const clock = new Date(controller.scheduledTime);
    if (env.QUANT_CUTOVER_AUDIT_FALLBACK_ENABLED === "true" &&
        [QUANT_CLOUD_CRON, EXISTING_CHINA_CLOSES_CRON, ASHARE_CRON].includes(controller.cron)) {
      const audit = quantCutoverAuditSlot(controller.scheduledTime);
      if (audit) ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, audit.id, controller.scheduledTime));
    }
    if (controller.cron === QUANT_CLOUD_CRON) {
      const stamp = controller.scheduledTime;
      const repair = env.QUANT_COLLECTION_RECOVERY_ENABLED === "true" && quantReadOnlyRepairSlot(stamp);
      if (repair && quantCloudRequests(repair.phase, env).length > 0) {
        ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, repair.id, stamp));
      }
      if (env.ICIM_PREOPEN_ENABLED === "true" && env.ICIM_PREOPEN_OWNER === "cloud") {
        const preopen = icimPreopenSlot(stamp);
        if (preopen) ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, preopen.id, preopen.scheduledTime));
      }
      const original = quantCloudSlot(stamp) ? stamp : stamp - 5 * 60_000;
      const slot = quantCloudSlot(original);
      if (slot && quantCloudRequests(slot.phase, env).length > 0) {
        ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, slot.id, original));
      }
      // Preserve both legacy times when this trigger replaces their shared cron.
      if (clock.getUTCMinutes() === 10) {
        if (clock.getUTCHours() === 7 && env.MICROCAP_BIWEEKLY_OPEN!=="true" && env.MEMBER_DAILY_ENABLED === "true") {
          ctx.waitUntil(dispatchWorkflow(env, "microcap-member-maintenance.yml", { task: "rebalance" }, stamp));
        }
        if (clock.getUTCHours() === 14 && env.PORTFOLIO_ENABLED === "true") {
          ctx.waitUntil(dispatchWorkflow(env, PORTFOLIO_WORKFLOW, {}, stamp));
        }
      }
      return;
    }
    const currentAshare = controller.cron === ASHARE_CRON || controller.cron === PREVIOUS_LATE_ASHARE_CRON;
    const valuationAshare = currentAshare || controller.cron === VALUATION_ASHARE_CRON;
    const groupedAshare = valuationAshare || controller.cron === PREVIOUS_ASHARE_CRON;
    if (groupedAshare || controller.cron === LEGACY_SUBA_CRON) {
      const hour = clock.getUTCHours();
      const minute = clock.getUTCMinutes();
      if ((hour === 9 || hour === 10) && minute === 30 && env.SUBA_ENABLED === "true") {
        ctx.waitUntil(dispatchSuba(env, controller.scheduledTime));
      } else if (valuationAshare && hour === 11 && minute >= 30 && minute <= 50 &&
                 clock.getUTCDay() >= 1 && clock.getUTCDay() <= 5 &&
                 env.ICIM_LEGULEGU_DAILY_ENABLED === "true") {
        ctx.waitUntil(minute < 50 ? startLeguleguDaily(env, controller.scheduledTime) : checkLeguleguDaily(env, clock));
      } else {
        const earlyPortfolio = groupedAshare && hour === 12 && (minute === 30 || minute === 50);
        const latePortfolio = currentAshare && hour === 13 && minute === 30;
        if ((earlyPortfolio || latePortfolio) && env.PORTFOLIO_ENABLED === "true") {
          ctx.waitUntil(dispatchWorkflow(env, PORTFOLIO_WORKFLOW, {}, controller.scheduledTime));
        }
        if (earlyPortfolio && env.ICIM_FIX12_DURABLE_CLOSE_ENABLED === "true") {
          ctx.waitUntil(startIcimNav(env, controller.scheduledTime));
        }
      }
      return;
    }
    if (controller.cron === "0 1 * * *" && env.ICIM_PREOPEN_ENABLED === "true") {
      const weekday = new Date(controller.scheduledTime).getUTCDay();
      if (weekday >= 1 && weekday <= 5) {
        if (env.ICIM_PREOPEN_OWNER === "cloud") {
          const preopen = icimPreopenSlot(controller.scheduledTime);
          if (preopen) ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, preopen.id, preopen.scheduledTime));
        } else if (!env.ICIM_PREOPEN_OWNER) {
          ctx.waitUntil(dispatchWorkflow(env, ICIM_WORKFLOW, {preopen: true}, controller.scheduledTime));
        }
      }
    }
    // Activation follows a verified seed and no-send acceptance. The existing
    // 16:00 route remains the sole route until this explicit deployment flag.
    if (controller.cron === REBALANCE_AND_LATE_PORTFOLIO_CRON && clock.getUTCHours() === 14) {
      if (clock.getUTCMinutes() === 10 && env.PORTFOLIO_ENABLED === "true") {
        ctx.waitUntil(dispatchWorkflow(env, PORTFOLIO_WORKFLOW, {}, controller.scheduledTime));
      }
      return;
    }
    if (controller.cron === "10 7 * * MON-FRI" ||
        (controller.cron === REBALANCE_AND_LATE_PORTFOLIO_CRON &&
         clock.getUTCHours() === 7 && clock.getUTCMinutes() === 10)) {
      if (env.MICROCAP_BIWEEKLY_OPEN==="true" || env.MEMBER_DAILY_ENABLED !== "true") return;
      ctx.waitUntil(dispatchWorkflow(env, "microcap-member-maintenance.yml", { task: "rebalance" }, controller.scheduledTime));
      return;
    }
    if (controller.cron === "0 1 * * *" && env.MICROCAP_BIWEEKLY_OPEN!=="true" && env.MEMBER_DAILY_ENABLED === "true") {
      const weekday = new Date(controller.scheduledTime).getUTCDay();
      if (weekday >= 1 && weekday <= 5) {
        if (env.MICROCAP_CLOUD_SOURCE_ENABLED === "true") {
          const slot = quantCloudSlot(controller.scheduledTime);
          if (slot?.phase === "source_prepare") {
            ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, slot.id, controller.scheduledTime));
          }
        } else {
          ctx.waitUntil(dispatchWorkflow(env, "microcap-member-maintenance.yml", { task: "maintenance" }, controller.scheduledTime));
        }
      }
    }
    // Keep both former cron expressions valid during Cloudflare propagation.
    const cron = controller.cron === EXISTING_CHINA_CLOSES_CRON
      ? `0 ${clock.getUTCHours()} * * MON-FRI` : controller.cron;
    if (cron === "0 12 * * MON-FRI" && env.ICIM_FIX12_DURABLE_CLOSE_ENABLED === "true") {
      ctx.waitUntil(startIcimNav(env, controller.scheduledTime));
    }
    const workflows = WORKFLOWS_BY_CRON[cron] ?? [];
    if (workflows.length === 0) throw new Error(`Unexpected cron trigger: ${controller.cron}`);
    ctx.waitUntil(Promise.all(workflows.map((workflow) => {
      const selected = workflow === "microcap-realtime-digest.yml" && env.MEMBER_DAILY_ENABLED === "true"
        ? "microcap-member-daily.yml" : workflow;
      return dispatchWorkflow(env, selected, INPUTS_BY_WORKFLOW[selected], controller.scheduledTime);
    })));
  },
};
