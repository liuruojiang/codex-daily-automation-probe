const SELECTOR_PATH = ".github/workflows/microcap-open.yml";
const BJT_OFFSET = 8 * 60 * 60_000;
const OWNER = "liuruojiang";

function beijingDay(timestamp) {
  return new Date(timestamp + BJT_OFFSET).toISOString().slice(0, 10);
}

export function openingFreezeSlot(stamp) {
  if (!Number.isSafeInteger(stamp)) return null;
  const local = new Date(stamp + BJT_OFFSET);
  if ([0, 6].includes(local.getUTCDay()) || local.getUTCHours() !== 9 ||
      ![10, 15, 20].includes(local.getUTCMinutes())) return null;
  const day = beijingDay(stamp);
  return { day, id: "microcap-opening-freeze-" + day, cutoff: Date.parse(day + "T09:25:00+08:00") };
}

async function readDecisionArchive(endpoint, headers, artifact, request, frozen = false) {
  if (!Number.isSafeInteger(artifact.id) || !Number.isSafeInteger(artifact.size_in_bytes) ||
      artifact.size_in_bytes < 100 || artifact.size_in_bytes > (frozen ? 128_000 : 16_000)) throw Error("decision archive size");
  const link = await request(endpoint + "artifacts/" + artifact.id + "/zip", {
    headers, redirect: "manual", signal: AbortSignal.timeout(9000),
  });
  if (link.status !== 302) throw Error("decision archive redirect");
  const url = new URL(link.headers.get("location"));
  if (url.protocol !== "https:" || url.username || url.password || url.port || !/\.(blob\.core\.windows\.net|githubusercontent\.com)$/.test(url.hostname))
    throw Error("unexpected archive host");
  const response = await request(url, {redirect: "manual", signal: AbortSignal.timeout(12_000)});
  if (!response.ok) throw Error("decision archive download");
  const data = new Uint8Array(await response.arrayBuffer());
  const hash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", data)),
    byte => byte.toString(16).padStart(2, "0")).join("");
  if (data.length !== artifact.size_in_bytes || artifact.digest !== "sha256:" + hash)
    throw Error("decision archive digest");
  const view = new DataView(data.buffer);
  const word = index => view.getUint16(index, true);
  const dword = index => view.getUint32(index, true);
  const end = data.length - 22;
  const directory = dword(end + 16);
  const start = 30 + word(26) + word(28);
  const decoder = new TextDecoder("utf-8", {fatal: true});
  if (dword(0) !== 0x04034b50 || dword(end) !== 0x06054b50 || word(end + 10) !== 1 ||
      directory + 46 > end || dword(directory) !== 0x02014b50 ||
      decoder.decode(data.slice(30, 30 + word(26))) !== (frozen ? "frozen.json" : "decision.json"))
    throw Error("decision archive layout");
  const size = dword(directory + 20);
  const unpacked = dword(directory + 24);
  if (unpacked > (frozen ? 120_000 : 12_000) || start + size > directory) throw Error("decision archive bounds");
  const block = data.slice(start, start + size);
  let bytes = block;
  if (word(8) === 8) {
    const stream = new Blob([block]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
    const reader = stream.getReader();
    const chunks = [];
    let length = 0;
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      length += value.length;
      if (length > unpacked) {
        await reader.cancel();
        throw Error("decision archive expanded beyond size");
      }
      chunks.push(value);
    }
    bytes = new Uint8Array(await new Blob(chunks).arrayBuffer());
  } else if (word(8) !== 0) throw Error("decision archive codec");
  if (bytes.length !== unpacked) throw Error("decision archive expanded size");
  if (frozen) return JSON.parse(decoder.decode(bytes));
  return {...JSON.parse(decoder.decode(bytes)), artifact: artifact.id, archive: hash};
}

function openingEpochMicros(value) {
  const match = typeof value === "string" && value.match(/T\d\d:\d\d:\d\d(?:\.(\d+))?(?:Z|[+-]\d\d:\d\d)$/);
  const millis = Date.parse(value);
  if (!match || !Number.isSafeInteger(millis * 1000)) throw Error("invalid opening timestamp");
  const fraction = (match[1] ?? "").padEnd(6, "0");
  return millis * 1000 + Number(fraction.slice(3, 6));
}

export async function openingInput(repo, headers, session, request = fetch) {
  const endpoint = "https://api.github.com/repos/" + repo + "/actions/";
  async function read(suffix) {
    const response = await request(endpoint + suffix, {headers, redirect: "manual", signal: AbortSignal.timeout(9000)});
    if (response.status !== 200) throw Error("decision lookup failed");
    return response.json();
  }
  const name = "micro-open-" + session;
  const list = await read("artifacts?name=" + name + "&per_page=20");
  if (!Array.isArray(list.artifacts) || list.artifacts.length !== list.total_count)
    throw Error("incomplete decision lookup");
  const candidates = new Map();
  let rejected = false;
  for (const artifact of list.artifacts) {
    if (artifact.name !== name || artifact.expired) continue;
    const runId = artifact.workflow_run?.id;
    if (!Number.isSafeInteger(runId)) throw Error("missing original decision run");
    const run = await read("runs/" + runId);
    const selector = run.path?.split("@")[0] === SELECTOR_PATH;
    const allowed = run.event === "schedule" ||
      (run.event === "workflow_dispatch" && run.actor?.login === OWNER && run.triggering_actor?.login === OWNER);
    if (!selector || !allowed || run.head_branch !== "main" || run.id !== runId ||
        run.repository?.full_name !== repo || run.head_repository?.full_name !== repo ||
        run.head_sha !== artifact.workflow_run.head_sha || run.status !== "completed")
      throw Error("decision origin unconfirmed");
    const packet = await readDecisionArchive(endpoint, headers, artifact, request);
    const decision = packet.decision;
    if (decision?.schema !== "free_biweekly_open_v1" || decision.production !== true ||
        !/^\d{4}-\d{2}-\d{2}$/.test(decision.day) || decision.day >= session ||
        decision.next_session !== session || !/^[0-9a-f]{64}$/.test(packet.digest))
      throw Error("decision identity");
    const multiSource = decision.day >= "2026-12-31";
    const started = openingEpochMicros(decision.day + (multiSource ? "T16:00:00+08:00" : "T15:10:00+08:00"));
    const deadline = openingEpochMicros(decision.day + "T23:00:00+08:00");
    const published = openingEpochMicros(artifact.created_at);
    const observed = openingEpochMicros(decision.observed);
    if (!Number.isFinite(published) || !Number.isFinite(observed) ||
        published < observed - 1_000_000 || observed < started) throw Error("decision chronology");
    if (decision.state === "READY" && (published > deadline || observed > deadline)) {
      rejected = true;
      continue;
    }
    const claimed = decision.day >= "2026-12-17";
    const carryAt = deadline + (claimed ? 5 * 60_000_000 : 0);
    if (decision.state !== "READY" && !(decision.state === "CARRY" && observed >= carryAt &&
        published >= carryAt && Array.isArray(decision.target) && decision.target.length === 0))
      throw Error("decision outcome");
    const jobs = await read("runs/" + runId + "/jobs?filter=all&per_page=100");
    if (claimed && decision.ranking_rule !== (multiSource ? "independent_two_of_three_cap_v2" : "em_cap_with_qq_rounding_confirmation_v1"))
      throw Error("decision requires the active ranking rule");
    if (!Array.isArray(jobs.jobs) || jobs.jobs.length !== jobs.total_count)
      throw Error("publication job listing incomplete");
    const uploads = [];
    for (const job of jobs.jobs) {
      if (job.run_id !== runId || job.head_sha !== run.head_sha) continue;
      const steps = job.steps ?? [];
      for (const step of steps) {
        if (step.name !== "Publish sealed opening decision" || step.conclusion !== "success" ||
            !(published >= openingEpochMicros(step.started_at) - 1_000_000 && published <= openingEpochMicros(step.completed_at) + 1_000_000))
          continue;
        if (claimed && !steps.some(reserve => reserve.name === "Reserve production decision once" &&
          reserve.conclusion === "success" && Number.isInteger(reserve.number) &&
          Number.isInteger(step.number) && reserve.number < step.number &&
          openingEpochMicros(reserve.completed_at) <= openingEpochMicros(step.started_at))) continue;
        uploads.push(openingEpochMicros(step.completed_at));
      }
    }
    if (uploads.length !== 1) throw Error("decision publication or durable reservation step unverified");
    // A successful end of upload proves completed publication without assuming
    // an undocumented relationship between artifact created_at and finalize.
    if (claimed && decision.state === "READY" && Math.max(observed, published, uploads[0]) > deadline) {
      rejected = true;
      continue;
    }
    const current = candidates.get(packet.digest);
    if (!current || uploads[0] < current.finished ||
        (uploads[0] === current.finished && artifact.id < current.packet.artifact))
      candidates.set(packet.digest, {finished: uploads[0], packet: {...packet, run: runId}});
  }
  if (candidates.size > 1) throw Error("conflicting sealed decisions");
  return candidates.values().next().value?.packet ?? (rejected ? "UNAVAILABLE" : "ABSENT");
}

export async function freezeOpening(env, slot, now = Date.now, request = fetch, delay = sleep) {
  let packet = "UNAVAILABLE";
  if (env.ASHARE_GITHUB_TOKEN) {
    const target = githubTarget(env, PORTFOLIO_WORKFLOW);
    for (let attempt = 0; attempt < 3; attempt++) {
      if (now() >= slot.cutoff) break;
      let stage = "lookup", status;
      const observe = async (url, options) => {
        stage = url instanceof URL ? "download" : url.endsWith("/zip") ? "link" :
          url.includes("/jobs?") ? "publication" : url.includes("/runs/") ? "origin" : "lookup";
        status = undefined;
        const response = await request(url, options);
        status = response.status;
        return response;
      };
      try {
        packet = await openingInput(target.repo, target.headers, slot.day, observe);
        break;
      } catch (error) {
        const reason = ["TimeoutError","AbortError","TypeError","SyntaxError"].includes(error?.name)
          ? error.name : !status ? "request_failed" : status >= 300 && status !== 302 ? "http_error" :
          error?.message === "decision archive digest" ? "digest_mismatch" : "validation_failed";
        console.warn({event:"microcap_opening_freeze_attempt_failed", session:slot.day,
          attempt:attempt+1, stage, status, reason});
        if (attempt < 2 && now() + 3000 < slot.cutoff) await delay(2000);
      }
    }
  }
  console.log({event:"microcap_opening_freeze_result",session:slot.day,
    outcome:packet?.decision?.state ?? packet, credential_configured:!!env.ASHARE_GITHUB_TOKEN});
  const asOf = now();
  if (asOf >= slot.cutoff) throw Error("opening decision observation missed the preopen cutoff");
  return {session: slot.day, as_of: new Date(asOf).toISOString(), packet};
}

async function readFrozenOpening(env, day, preserveNegative = false, health = false) {
  try {
    const {status, output} = await datedState(env.QUANT_CLOUD_SLOT, "microcap-opening-freeze-" + day);
    if (health && ["errored","terminated"].includes(status))
      return {opening_health:"UNREADABLE",session:day};
    if (status !== "complete" || output?.session !== day ||
        !(Date.parse(output?.as_of) >= Date.parse(day + "T09:10:00+08:00") &&
          Date.parse(output?.as_of) < Date.parse(day + "T09:25:00+08:00"))) return undefined;
    const packet = output.packet;
    if (packet?.decision?.next_session === day) {
      if (packet.decision.state === "READY" && !Array.isArray(packet.opening_quotes?.rows)) return undefined;
      return {...packet, opening_session: day, as_of: output.as_of};
    }
    if (!["ABSENT", "UNAVAILABLE"].includes(output.packet)) return undefined;
    return preserveNegative
      ? {state: output.packet, opening_session: day, as_of: output.as_of}
      : output.packet;
  } catch {
    return undefined;
  }
}

// Use the existing private Actions reader and signer. The archive key and proof
// stay private. A missing/corrupt history entry must never become a negative receipt.
export async function archivedHistory(env, session, request = fetch) {
  const {repo, headers} = githubTarget(env, PORTFOLIO_WORKFLOW);
  const endpoint = "https://api.github.com/repos/" + repo + "/actions/";
  const name = "microcap-frozen-v2-" + session;
  async function get(path) {
    const res = await request(endpoint + path, {headers, redirect:"manual", signal:AbortSignal.timeout(5000)});
    if (!res.ok) throw Error("archive lookup failed");
    return res.json();
  }
  const list = await get("artifacts?name=" + name + "&per_page=10");
  if (!Array.isArray(list.artifacts) || list.artifacts.length !== list.total_count)
    throw Error("incomplete archive lookup");
  const found = list.artifacts.filter(a => !a.expired && a.name === name);
  if (!found.length) return undefined;
  if (found.length > 3) throw Error("ambiguous archive history");
  let accepted;
  for (const a of found) {
    const id = a.workflow_run?.id;
    if (!Number.isSafeInteger(id) || id <= 0) throw Error("archive owner missing");
    const run = await get("runs/" + id);
    if (run.id !== id || run.head_branch !== "main" || run.event !== "workflow_dispatch" ||
        run.path?.split("@")[0] !== ".github/workflows/microcap-opening-archive.yml" ||
        run.head_sha !== a.workflow_run.head_sha || !/^[a-f0-9]{40}$/.test(run.head_sha) ||
        run.repository?.full_name !== repo || run.head_repository?.full_name !== repo ||
        run.actor?.login !== OWNER || run.triggering_actor?.login !== OWNER ||
        run.display_title !== "Microcap opening archive " + session)
      throw Error("archive owner differs");
    const e = await readDecisionArchive(endpoint,headers,a,request,true);
    if (e.schema !== "microcap_original_opening_archive_v2" || e.key_version !== "archive-hmac-v1" ||
        e.session !== session || e.dispatch_key !== "microcap-intraday-" + session ||
        e.by_session !== "{}" || typeof e.packet !== "string" || new TextEncoder().encode(e.packet).length > 56000 ||
        !/^[a-f0-9]{64}$/.test(e.proof) || !/^[a-f0-9]{64}$/.test(env.MICROCAP_ARCHIVE_HMAC_V1 ?? ""))
      throw Error("archive identity differs");
    const bytes = new TextEncoder().encode(e.packet);
    const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes)),
      b=>b.toString(16).padStart(2,"0")).join("");
    const key = await crypto.subtle.importKey("raw",new TextEncoder().encode(env.MICROCAP_ARCHIVE_HMAC_V1),
      {name:"HMAC",hash:"SHA-256"},false,["verify"]);
    if (digest !== e.packet_sha256 || !await crypto.subtle.verify("HMAC",key,
        Uint8Array.from(e.proof.match(/../g),x=>parseInt(x,16)),
        new TextEncoder().encode([e.dispatch_key,e.packet,e.by_session].join("\n"))))
      throw Error("archive signature differs");
    const packet = JSON.parse(e.packet);
    const at = Date.parse(packet.as_of);
    if (packet.opening_session !== session || !/(?:Z|[+-]\d\d:\d\d)$/.test(packet.as_of) ||
        !(at >= Date.parse(session+"T09:10:00+08:00") && at < Date.parse(session+"T09:25:00+08:00")) ||
        !/^\d{4}-\d{2}-\d{2}$/.test(e.signal_day) || e.signal_day >= session ||
        (accepted && accepted.packet !== e.packet)) throw Error("archive time or conflict");
    if (packet.decision) {
      if (packet.state !== undefined || !["READY","CARRY"].includes(e.state) ||
          packet.decision.state !== e.state || packet.decision.day !== e.signal_day ||
          packet.decision.next_session !== session ||
          (e.state === "READY" && !Array.isArray(packet.opening_quotes?.rows)))
        throw Error("archive decision differs");
    } else if (!["ABSENT","UNAVAILABLE"].includes(e.state) || packet.state !== e.state)
      throw Error("archive missing signed outcome");
    accepted = e;
  }
  console.log(JSON.stringify({event:"microcap_archived_opening_verified",session,sha256:accepted.packet_sha256}));
  return ["ABSENT","UNAVAILABLE"].includes(accepted.state) ? accepted.state : JSON.parse(accepted.packet);
}

export async function readRecentOpening(env, day, request = fetch) {
  const targetTime = Date.parse(day + "T00:00:00Z");
  const sessions = [day];
  for (let offset = 1; offset <= 7; offset++) {
    const stamp = new Date(targetTime - offset * 86_400_000);
    if (![0, 6].includes(stamp.getUTCDay())) sessions.push(stamp.toISOString().slice(0, 10));
  }
  const values = await Promise.all(sessions.map(async session =>
    [session, await readFrozenOpening(env, session)]));
  if (env.ASHARE_GITHUB_TOKEN && env.MICROCAP_ARCHIVE_HMAC_V1) {
    await Promise.all(values.map(async row => {
      const [session, live] = row;
      if (session === day || live !== undefined) return;
      try {
        row[1] = await archivedHistory(env, session, request);
      } catch {
        console.error(JSON.stringify({event:"microcap_archived_opening_unverified",session}));
      }
    }));
  }
  return Object.fromEntries(values.filter(([, packet]) => packet !== undefined));
}


export async function signOpeningHandoff(env, dispatchKey, packet, history, keyName = "MICROCAP_OPEN_HANDOFF_KEY") {
  const secret = env[keyName];
  if (!/^[a-f0-9]{64}$/.test(secret ?? "")) throw Error("Opening handoff signer is not configured");
  const utf8 = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", utf8.encode(secret),
    {name: "HMAC", hash: "SHA-256"}, false, ["sign"]);
  const signature = await crypto.subtle.sign("HMAC", key, utf8.encode([dispatchKey, packet, history].join("\n")));
  return Array.from(new Uint8Array(signature), byte => byte.toString(16).padStart(2, "0")).join("");
}


export async function archiveOpeningPacket(env, scheduledTime, request = fetch, day = beijingDay(scheduledTime)) {
  const frozen = await readFrozenOpening(env, day, true);
  if (!frozen || !["READY", "CARRY", "ABSENT", "UNAVAILABLE"].includes(frozen.decision?.state ?? frozen.state))
    return;
  return dispatchOpeningProof(env, day, frozen, request, false);
}

// Dispatch hints only, checked against every day of the pinned exchange
// calendar in CI. Only the private verifier may establish R and compare the
// signed outcome with the prior night. A missing artifact index cannot do so.
const OPENING_RECHECK_DAYS = new Set([
  "2027-01-04", "2027-01-15", "2027-01-29", "2027-02-16", "2027-02-26", "2027-03-12",
  "2027-03-26", "2027-04-09", "2027-04-23", "2027-05-07", "2027-05-21", "2027-06-04",
  "2027-06-18", "2027-07-02", "2027-07-16", "2027-07-30", "2027-08-13", "2027-08-27",
  "2027-09-10", "2027-09-24", "2027-10-11", "2027-10-22", "2027-11-05", "2027-11-19",
  "2027-12-03", "2027-12-17", "2027-12-31",
]);

// A check never writes an archive. Only a completed freeze can supply a receipt.
// 09:25 READY normally sleeps until 09:35. At 09:40 alert on missing output too.
export async function checkOpeningHealth(env, stamp, request = fetch) {
  const day = beijingDay(stamp);
  const early = new Date(stamp).getUTCMinutes() === 25;
  const frozen = await readFrozenOpening(env, day, true, true);
  if (frozen?.decision?.state === "CARRY") return;
  if (frozen?.opening_quotes?.rows?.length) {
    // A partial or stale batch is still evidence, but it may contain no executable
    // pairs. Use the same native evaluator as the daily report on changed rosters.
    const {prior, target} = frozen.decision;
    if (Array.isArray(prior) && Array.isArray(target) && target.every(code => prior.includes(code))) return;
  }
  if (!frozen && early) return;
  if (frozen?.state === "ABSENT" && (early || !OPENING_RECHECK_DAYS.has(day))) {
    const {repo, headers} = githubTarget(env, PORTFOLIO_WORKFLOW);
    try {
      const response = await request("https://api.github.com/repos/" + repo +
        "/actions/artifacts?name=micro-open-" + day + "&per_page=1",
        {headers, redirect:"manual", signal:AbortSignal.timeout(9000)});
      if (response.ok && (await response.json()).total_count === 0) return;
    } catch {
      console.warn({event:"microcap_opening_health_lookup_failed",session:day});
    }
  }
  await dispatchOpeningProof(env, day, frozen ?? {opening_health:"UNREADABLE",session:day}, request, true);
}

async function dispatchOpeningProof(env, day, frozen, request, checkOnly) {
  const dispatchKey = "microcap-intraday-" + day;
  const packet = JSON.stringify(frozen);
  if (new TextEncoder().encode(packet).length > 56000) throw Error("Opening archive envelope exceeds its bound");
  const history = "{}";
  const keyVersion = "archive-hmac-v1";
  const proof = await signOpeningHandoff(env, dispatchKey, packet, history, "MICROCAP_ARCHIVE_HMAC_V1");
  const {repo, headers} = githubTarget(env, PORTFOLIO_WORKFLOW);
  const response = await request(
    "https://api.github.com/repos/" + repo + "/actions/workflows/microcap-opening-archive.yml/dispatches",
    {method: "POST", headers: {...headers, "Content-Type": "application/json"}, redirect:"manual",
     signal: AbortSignal.timeout(16000),
     body: JSON.stringify({ref: "main", inputs: {session: day, dispatch_key: dispatchKey, packet, history, key_version: keyVersion, proof, ...(checkOnly ? {alert_only:true} : {})}})});
  if (!response.ok) throw Error("Private opening archive dispatch rejected (" + response.status + ")");
}


export async function recoverOpeningArchive(env, scheduledTime, request = fetch) {
  const day = beijingDay(scheduledTime);
  const anchor = Date.parse(day + "T00:00:00Z");
  const after = new Date(anchor - 8 * 86_400_000).toISOString();
  const {repo, headers} = githubTarget(env, PORTFOLIO_WORKFLOW);
  const url = "https://api.github.com/repos/" + repo +
    "/actions/workflows/microcap-opening-archive.yml/runs?event=workflow_dispatch&branch=main&per_page=100&created=" +
    encodeURIComponent(">=" + after);
  const response = await request(url, {headers, redirect:"manual", signal: AbortSignal.timeout(9000)});
  if (!response.ok) throw Error("Opening archive backfill lookup failed");
  const {total_count, workflow_runs: runs} = await response.json();
  if (!Array.isArray(runs) || runs.length !== total_count) throw Error("Opening archive backfill listing incomplete");
  // Dispatch at most one still-unverified session, never a new inference from prices.
  for (let offset = 1; offset <= 7; offset++) {
    const previous = new Date(anchor - offset * 86_400_000);
    if ([0, 6].includes(previous.getUTCDay())) continue;
    const old = previous.toISOString().slice(0, 10);
    if (runs.some(run => run.event === "workflow_dispatch" && run.head_branch === "main" &&
      run.repository?.full_name === repo && run.actor?.login === OWNER &&
      run.display_title === "Microcap opening archive " + old &&
      (run.status !== "completed" || run.conclusion === "success"))) continue;
    if (await readFrozenOpening(env, old, true)) {
      await archiveOpeningPacket(env, scheduledTime, request, old);
      return;
    }
  }
}


function splitTencentLine(line) {
  const result = [];
  let begin = 0;
  for (let i = 0; i < line.length; i++) {
    const byte = line[i];
    if (byte >= 0x81 && byte <= 0xfe) {
      if (line[i + 1] >= 0x30 && line[i + 1] <= 0x39) i += 3;
      else i += 1;
    } else if (byte === 0x7e) {
      result.push(line.slice(begin, i));
      begin = i + 1;
    }
  }
  result.push(line.slice(begin));
  return result;
}


function openingErrorDetail(error) {
  const type = error instanceof Error && typeof error.name === "string" ? error.name : typeof error;
  const detail = error instanceof Error ? error.message : error;
  const text = typeof detail === "string" ? detail : "Non-error value thrown";
  const message = text.slice(0, 512)
    .replace(/https?:\/\/[^\s]+/gi, "[url]")
    .replace(/\b(?:bearer\s+|(?:token|password|secret|api[-_ ]?key)["']?\s*[:=]\s*["']?)[^\s,;"'}]+/gi, "[redacted]")
    .replace(/[\r\n\t]/g, " ")
    .slice(0, 300);
  return {type: type.slice(0, 48), message};
}

function logOpeningCaptureError(frozen, phase, error) {
  const detail = openingErrorDetail(error);
  const cause = error instanceof Error && error.cause !== undefined ? openingErrorDetail(error.cause) : undefined;
  console.warn({
    event: "microcap_opening_capture_error", phase, session: frozen.session,
    instance_id: "microcap-opening-freeze-" + frozen.session,
    error_type: detail.type, message: detail.message, cause,
  });
}

function failedOpeningCapture(frozen, reason, timestamp) {
  const begin = Date.parse(frozen.session + "T09:30:00+08:00");
  if (!Number.isFinite(timestamp) || timestamp < begin || beijingDay(timestamp) !== frozen.session)
    throw Error("Opening quote failure cannot be dated to the original session");
  const opening_quotes = {observed_at: new Date(timestamp).toISOString(), rows: [], batch_sha256: [], reason};
  return {...frozen, packet: {...frozen.packet, opening_quotes}};
}

export async function sealOpeningQuotes(frozen, step, now = Date.now, request = fetch) {
  if (frozen.packet?.decision?.state !== "READY") return frozen;
  const captureAt = new Date(frozen.session + "T09:35:00+08:00");
  try {
    if (now() < captureAt.getTime()) await step.sleepUntil("Wait for regular opening quotes", captureAt);
    return await step.do("Capture the single opening quote record", {
      retries: {limit: 0, delay: "1 second"}, timeout: "45 seconds",
    }, () => captureOpeningQuotes(frozen, now, request));
  } catch (error) {
    // The runtime may time out the entire step, outside the capture callback.
    return step.do("Record failed opening quote step", {
      retries: {limit: 0, delay: "1 second"}, timeout: "10 seconds",
    }, () => {
      const failedAt = now();
      logOpeningCaptureError(frozen, "workflow_step", error);
      return failedOpeningCapture(frozen, "opening quote workflow step failed", failedAt);
    });
  }
}

export async function captureOpeningQuotes(frozen, now = Date.now, request = fetch) {
  if (frozen.packet?.decision?.state !== "READY") return frozen;
  const begin = Date.parse(frozen.session + "T09:30:00+08:00");
  const end = Date.parse(frozen.session + "T09:45:00+08:00");
  const started = now();
  if (started < begin || started >= end)
    return failedOpeningCapture(frozen, "outside opening quote window", started);
  const {prior, target} = frozen.packet.decision;
  const valid = codes => Array.isArray(codes) && new Set(codes).size === 100 && codes.length === 100 &&
    codes.every(code => /^(?:00[0-3]|30[01]|60[0135]|688)\d{3}$/.test(code));
  if (!valid(prior) || !valid(target))
    return failedOpeningCapture(frozen, "decision does not contain valid members", now());
  const codes = [...new Set([...prior, ...target])].sort();
  const groups = [codes.slice(0, 100), codes.slice(100)].filter(group => group.length);
  try {
    const evidence = await Promise.all(groups.map(async group => {
      const ids = group.map(code => (code[0] === "6" ? "sh" : "sz") + code);
      let response;
      try {
        response = await request("https://qt.gtimg.cn/q=" + ids.join(","), {
          headers: {"User-Agent": "Mozilla/5.0"}, redirect: "manual", signal: AbortSignal.timeout(15_000),
        });
      } catch (error) {
        throw new Error("opening quote upstream request failed", {cause: error});
      }
      if (!response.ok) throw Error("opening quote upstream HTTP " + response.status);
      const bytes = await response.arrayBuffer();
      if (bytes.byteLength > 256_000) throw Error("opening quote response too large");
      const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
        byte => byte.toString(16).padStart(2, "0")).join("");
      const dates = new Set();
      const observed = [];
      const raw = new Uint8Array(bytes);
      const ascii = new TextDecoder("utf-8", {fatal: true});
      let cursor = 0;
      while (cursor < raw.length) {
        let endOfLine = raw.indexOf(0x0a, cursor);
        if (endOfLine < 0) endOfLine = raw.length;
        const fields = splitTencentLine(raw.subarray(cursor, endOfLine));
        cursor = endOfLine + 1;
        if (fields.length < 49) continue;
        const code = ascii.decode(fields[2]);
        const prefix = "v_" + (code[0] === "6" ? "sh" : "sz") + code;
        const identity = ascii.decode(fields[0]);
        if (!group.includes(code) || dates.has(code) ||
            !(identity === prefix || identity.startsWith(prefix + '="')) ||
            fields[1].length > 180) throw Error("opening quote member identity");
        dates.add(code);
        const name = "gb18030:" + btoa(String.fromCharCode(...fields[1]));
        observed.push([code, name, ...[4, 5, 6, 30, 47, 48].map(index => ascii.decode(fields[index]))]);
      }
      return {digest, observed};
    }));
    const completed = now();
    if (completed >= end) return failedOpeningCapture(frozen, "opening quote capture finished after cutoff", completed);
    return {...frozen, packet: {...frozen.packet, opening_quotes: {observed_at: new Date(completed).toISOString(),
      rows: evidence.flatMap(part => part.observed), batch_sha256: evidence.map(part => part.digest)}}};
  } catch (error) {
    const failedAt = now();
    logOpeningCaptureError(frozen, "quote_capture", error);
    return failedOpeningCapture(frozen, "opening quote transport or identity failed", failedAt);
  }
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
  "01:00": "source_prepare", "02:00": "prepare", "03:00": "1100", "03:40": "1140", "06:40": "intraday",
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

async function dispatchWorkflow(env, workflow, inputs = INPUTS_BY_WORKFLOW[workflow], scheduledTime, expires = Infinity) {
  const { repo, headers } = githubTarget(env, workflow);
  const key = dispatchKey(workflow, inputs, scheduledTime);
  if (workflow === SUBA_WORKFLOW) {
    inputs = { validation_only: false, recover_current_session: key };
  } else if (workflow === PORTFOLIO_WORKFLOW) {
    const early = inputs.early_slot;
    inputs = inputs.readback_closeout
      ? { date: key, readback_closeout: true, readback_slot: inputs.readback_slot }
      : { date: key, [inputs.deliver_suba ? "deliver_suba" : "deliver_portfolio"]: true };
    if (early) inputs.early_slot=early;
  } else if (workflow === PRIVATE_SOURCE_WORKFLOW) {
    inputs = { session: key, mode: "source_prepare" };
  } else if (key) {
    inputs = { ...inputs, dispatch_key: key };
  }
  if (workflow === "microcap-member-daily.yml" && env.MICROCAP_OPEN_FREEZE_ENABLED === "true" && !inputs.cloud_prepare) {
    const day = beijingDay(scheduledTime);
    const recent = await readRecentOpening(env, day);
    const current = recent[day] ?? "UNAVAILABLE";
    inputs.opening_packet = typeof current === "string" ? current : JSON.stringify(current);
    inputs.opening_packets_by_session = JSON.stringify(recent);
    inputs.opening_proof = await signOpeningHandoff(env, key, inputs.opening_packet, inputs.opening_packets_by_session);
  }
  const url = "https://api.github.com/repos/"+repo+"/actions/workflows/"+workflow+"/dispatches";
  let lastError;
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    if (Date.now() >= expires) throw Error("Intraday dispatch window has expired");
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

async function datedState(binding, id) {
  const instance = await binding.get(id);
  try {
    const result = await instance.status();
    try {
      return {status:result.status,output:result.output == null ? null : JSON.parse(JSON.stringify(result.output))};
    } finally { result?.[Symbol.dispose]?.(); }
  } finally { instance?.[Symbol.dispose]?.(); }
}

async function startDatedWorkflow(binding, id, scheduledTime) {
  try {
    const instance = await binding.create({ id, params: { scheduledTime } });
    instance?.[Symbol.dispose]?.();
  } catch (error) {
    // The same scheduled event may be delivered again. Never dispatch a second run.
    let status;
    try {
      status = (await datedState(binding,id)).status;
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

// The final legacy session (2026-12-18) was committed at sequence 61.
// Do not create a dated instance even if a stale deployment flag is restored.
const ICIM_PREOPEN_END = Date.parse("2026-12-21T00:00:00+08:00");
export function icimPreopenSlot(scheduledTime) {
  if (scheduledTime >= ICIM_PREOPEN_END) return null;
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
  if (env.ICIM_PREOPEN_OWNER !== "cloud" || now >= ICIM_PREOPEN_END || now < slot.scheduledTime ||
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
  if (minute === "02:15" || minute === "06:50") {
    const phase = minute === "02:15" ? "prepare" : "intraday";
    const original = Date.parse(day + (phase === "prepare" ? "T02:00:00Z" : "T06:40:00Z"));
    return { phase, original, id: `quant-cloud-verify-${phase}-${day}` };
  }
  return null;
}

export async function reconcileCloudRepairs(step, env, repair) {
  const outcomes = await Promise.allSettled(quantCloudRequests(repair.phase, env).map(async ([workflow, inputs]) =>
    step.do("Reconcile original no-send run " + workflow, {
      retries: { limit: 0, delay: "1 second" }, timeout: "2 minutes",
    }, () => repairQuantReadOnly(env, workflow, inputs, repair))));
  const failures = outcomes.filter(row => row.status === "rejected");
  if (failures.length) throw new AggregateError(failures.map(row => row.reason), "Cloud repair needs reconciliation");
  return outcomes.map(row => row.value);
}

export async function repairQuantReadOnly(env, workflow, inputs, slot, now = Date.now()) {
  const allowed = quantCloudRequests(slot.phase, env).some(([name, accepted]) =>
    name === workflow && Object.keys(accepted).length === Object.keys(inputs).length &&
    Object.entries(accepted).every(([key, value]) => inputs[key] === value));
  if (!allowed || !["microcap-member-daily.yml", ICIM_CLOUD_WORKFLOW].includes(workflow) ||
      !Number.isSafeInteger(now) || quantCloudSlot(slot.original)?.phase !== slot.phase ||
      now < slot.original + (slot.phase === "intraday" ? 10 : 13) * 60_000 ||
      now >= slot.original + (slot.phase === "intraday" ? 15 : 35) * 60_000) {
    throw new Error("Original no-send recovery window or route differs");
  }
  const expires = slot.phase === "intraday" ? slot.original + 15 * 60_000 : Infinity;
  const key = dispatchKey(workflow, inputs, slot.original);
  const { repo, headers } = githubTarget(env, workflow);
  const api = `https://api.github.com/repos/${repo}/actions`;
  const query = new URLSearchParams({ event: "workflow_dispatch", branch: "main", per_page: "100",
    // Include earlier same-day dispatches during cutover. Reject them below instead of posting twice.
    created: ">=" + new Date(slot.phase === "intraday"
      ? Date.parse(beijingDay(slot.original) + "T00:00:00+08:00") : slot.original - 60_000).toISOString() });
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
    await dispatchWorkflow(env, workflow, inputs, slot.original, expires);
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
  if (Date.now() >= expires) throw Error("Intraday retry window has expired");
  const response = await fetch(`${api}/runs/${run.id}/rerun-failed-jobs`, {
    method: "POST", headers, signal: AbortSignal.timeout(20000),
  });
  if (!response.ok) throw new Error("Retry was not confirmed. Reconcile the original run before repeating");
  return { ...result, status: "requested_original_failed_job_once" };
}

export function dispatchQuantCloudSlot(env, workflow, inputs, scheduledTime) {
  if (!quantCloudSlot(scheduledTime)) throw new Error("Invalid original quant cloud slot");
  return dispatchWorkflow(env, workflow, inputs, scheduledTime,
    quantCloudSlot(scheduledTime).phase === "intraday" ? scheduledTime + 8 * 60_000 : Infinity);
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

// Check the exact dated delivery and original ledger before releasing the portfolio.
async function earlyDelivered(env, stamp) {
  const { repo, headers } = githubTarget(env, ICIM_WORKFLOW);
  const day = new Date(stamp).toISOString().slice(0,10);
  const read = async path => {
    for (let attempt=0; ; ++attempt) {
      try {
        const resp = await fetch("https://api.github.com/repos/"+repo+"/actions/"+path,
          {headers,signal:AbortSignal.timeout(15000)});
        if (resp.ok) return await resp.json();
        if (resp.status<500) throw Object.assign(Error("ICIM delivery lookup failed: "+resp.status),{permanent:true});
        throw Error("ICIM delivery lookup failed: "+resp.status);
      } catch (error) {
        if (attempt || error.permanent) throw error;
        await sleep(500);
      }
    }
  };
  const since = encodeURIComponent(">="+day+"T09:30:00Z");
  const runs = await read("workflows/"+ICIM_WORKFLOW+"/runs?branch=main&event=workflow_dispatch&per_page=100&created="+since);
  const marker = new RegExp("^ic-im-v1-4-r1-[0-9a-f]{12}-close_confirmed-digest-delivered-"+day+"-[0-9a-f]{12}$");
  const restored=[], originals=new Map();
  for (const run of runs.workflow_runs) {
    if (run.display_title !== "icim-dispatch:icim-close-"+day ||
        run.path !== ".github/workflows/"+ICIM_WORKFLOW || run.repository?.full_name !== repo ||
        !["success","failure"].includes(run.conclusion) || run.head_branch !== "main" ||
        !(Date.parse(run.created_at)>=Date.parse(day+"T09:30:00Z") && Date.parse(run.created_at)<stamp)) continue;
    const result = await read("runs/"+run.id+"/artifacts?per_page=100");
    const artifacts = result.artifacts.filter(a=>a.expired===false && a.workflow_run?.id===run.id &&
      a.workflow_run.head_sha===run.head_sha);
    const names = artifacts.map(a=>a.name);
    if (names.includes("ic-im-v1-4-r1-ledger")) {
      if (names.some(n=>marker.test(n) && names.includes(n+"-smtp-accepted") && names.includes(n+"-send-intent"))) return true;
      originals.set(String(run.id),artifacts);
    }
    for (const name of names.filter(n=>marker.test(n))) {
      for (const link of names) {
        const m=/^icim-verified-receipt-([1-9][0-9]*)-([1-9][0-9]*)$/.exec(link);
        if (m) restored.push({name,run:m[1],artifact:m[2]});
      }
    }
  }
  return restored.some(({name,run,artifact})=>{
    const source=originals.get(run);
    return source?.some(a=>a.name===name+"-send-intent") &&
      source.some(a=>a.name===name+"-smtp-accepted" && String(a.id)===artifact);
  });
}

async function dispatchEarlyReport(env,stamp,utc) {
  const early_slot = new Date(stamp).toISOString();
  const deadline = stamp+15*60000;
  if (utc>="10:00" && await earlyDelivered(env,stamp)) {
    if (env.PORTFOLIO_ENABLED==="true") await dispatchWorkflow(env,PORTFOLIO_WORKFLOW,{early_slot},stamp,deadline);
    return;
  }
  if (utc==="12:00") return;
  await dispatchWorkflow(env,ICIM_WORKFLOW,{...INPUTS_BY_WORKFLOW[ICIM_WORKFLOW],early_slot},stamp,deadline);
}

export async function earlyClose(env, stamp) {
  const utc = new Date(stamp).toISOString().slice(11,16);
  if (Date.now()<stamp || Date.now()>=stamp+15*60000) throw Error("Expired early dispatch");
  if (utc==="08:45") {
    if (env.SUBA_ENABLED==="true") await dispatchSuba(env,stamp);
    return;
  }
  if (env.ICIM_LEGULEGU_DAILY_ENABLED!=="true" || env.ICIM_FIX12_DURABLE_CLOSE_ENABLED!=="true") return;
  const actions = [dispatchEarlyReport(env,stamp,utc)];
  if (utc>="09:30") actions.push(startIcimNav(env,stamp));
  const failures=(await Promise.allSettled(actions)).filter(r=>r.status==="rejected");
  if (failures.length) throw failures[0].reason;
}

export default {
  async scheduled(controller, env, ctx) {
    const clock = new Date(controller.scheduledTime);
    if (env.QUANT_CUTOVER_AUDIT_FALLBACK_ENABLED === "true" &&
        [QUANT_CLOUD_CRON, EXISTING_CHINA_CLOSES_CRON, ASHARE_CRON].includes(controller.cron)) {
      const audit = quantCutoverAuditSlot(controller.scheduledTime);
      if (audit) ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, audit.id, controller.scheduledTime));
    }
    if (controller.cron === "*/5 * * * *") {
      const stamp = controller.scheduledTime;
      const repair = env.QUANT_COLLECTION_RECOVERY_ENABLED === "true" && quantReadOnlyRepairSlot(stamp);
      if (repair?.phase === "intraday" && quantCloudRequests(repair.phase, env).length > 0)
        ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, repair.id, stamp));
      return;
    }
    if (controller.cron === QUANT_CLOUD_CRON) {
      const stamp = controller.scheduledTime;
      if (env.MICROCAP_OPEN_FREEZE_ENABLED === "true" && env.ASHARE_GITHUB_TOKEN &&
          clock.getUTCMinutes() === 20 && [2, 6].includes(clock.getUTCHours()))
        ctx.waitUntil(archiveOpeningPacket(env, stamp));
      if (env.MICROCAP_OPEN_FREEZE_ENABLED === "true" && env.ASHARE_GITHUB_TOKEN &&
          clock.getUTCHours() === 6 && clock.getUTCMinutes() === 25)
        ctx.waitUntil(recoverOpeningArchive(env, stamp));
      if (env.MICROCAP_OPEN_FREEZE_ENABLED === "true" && env.ASHARE_GITHUB_TOKEN &&
          clock.getUTCHours() === 1 && [25,40].includes(clock.getUTCMinutes()))
        ctx.waitUntil(checkOpeningHealth(env, stamp));
      const freeze = env.MICROCAP_OPEN_FREEZE_ENABLED === "true" && openingFreezeSlot(stamp);
      if (freeze) ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, freeze.id, stamp));
      const repair = env.QUANT_COLLECTION_RECOVERY_ENABLED === "true" && quantReadOnlyRepairSlot(stamp);
      if (repair?.phase === "prepare" && quantCloudRequests(repair.phase, env).length > 0) {
        ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, repair.id, stamp));
      }
      if (env.ICIM_PREOPEN_ENABLED === "true" && env.ICIM_PREOPEN_OWNER === "cloud") {
        const preopen = icimPreopenSlot(stamp);
        if (preopen) ctx.waitUntil(startDatedWorkflow(env.QUANT_CLOUD_SLOT, preopen.id, preopen.scheduledTime));
      }
      const aligned = Math.floor(stamp / 60_000) * 60_000;
      const original = quantCloudSlot(aligned) ? aligned : aligned - 5 * 60_000;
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
    if (controller.cron === "0 1 * * *" && controller.scheduledTime < ICIM_PREOPEN_END && env.ICIM_PREOPEN_ENABLED === "true") {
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
