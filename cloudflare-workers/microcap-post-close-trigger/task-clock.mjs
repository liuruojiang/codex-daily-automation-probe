// One scheduled tick can start several independently durable slots.
// Both clocks use exactly the same instance ID. No inbound HTTP interface.
const MINUTE = 60_000;
const clocks = new Map();
const days = ["Sun","Mon","Tue","Wed","Thu","Fri","Sat"];
export const PRIMARY = "*/5 * * * *";
export const SECONDARY = "2,7,12,17,22,27,32,37,42,47,52,57 * * * *";
export const targets = new Map([
  ["monthly", [null,"MONTHLY_CLOCK_APP"]],
  ["allocation", ["liuruojiang/multi-asset-allocation","ASHARE_GITHUB_TOKEN"]],
  ["automation", ["liuruojiang/codex-daily-automation-probe","GITHUB_TOKEN"]],
]);

function local(timeZone, stamp) {
  if (!clocks.has(timeZone)) clocks.set(timeZone, new Intl.DateTimeFormat("en-US", {
    timeZone, weekday:"short",year:"numeric",month:"2-digit",day:"2-digit",
    hour:"2-digit",minute:"2-digit",hourCycle:"h23"
  }));
  return Object.fromEntries(clocks.get(timeZone).formatToParts(stamp).map(x => [x.type,x.value]));
}

function record(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function registry(raw, extra) {
  const tasks = JSON.parse(raw);
  if (extra !== undefined) {
    const additions = JSON.parse(extra);
    if (!Array.isArray(additions)) throw Error("Invalid extension");
    tasks.push(...additions);
  }
  if (!Array.isArray(tasks) || !tasks.length) throw Error("Missing registered tasks");
  const ids = new Set(), routes = new Map();
  for (const t of tasks) {
    if (!record(t)) throw Error("Invalid task entry");
    const route = t.target + "/" + t.workflow;
    if (typeof t.id !== "string" || t.id === "pulse" || /^(takeover|review|recheck|claim)-/.test(t.id) ||
        !/^[a-z][a-z0-9-]{1,48}$/.test(t.id) ||
        ids.has(t.id) ||
        typeof t.enabled !== "boolean" || !targets.has(t.target) ||
        typeof t.workflow !== "string" || !/^[a-zA-Z0-9_-]+\.ya?ml$/.test(t.workflow) ||
        typeof t.job !== "string" || !t.job.trim() || t.job !== t.job.trim() ||
        typeof t.title !== "string" || !(t.title.includes("{slot}") ||
          (t.title.includes("{date}") && t.inputs?.dispatch_key?.includes?.("{date}") &&
           record(t.times) && Object.values(t.times).flat().length === 1)) ||
        typeof t.calendar !== "string" || !t.calendar ||
        !Array.isArray(t.days) || !t.days.length || !t.days.every(d => days.includes(d)) ||
        !record(t.times) || !Object.keys(t.times).length || !record(t.inputs) ||
        !Object.values(t.inputs).includes("{slot}") ||
        !Object.values(t.inputs).every(v => typeof v === "boolean" || typeof v === "string" || Number.isFinite(v)))
      throw Error("Invalid or conflicting task: " + t.id);
    // Both clocks may still carry the former private binding.
    if (t.id==="mom-cn-long" && t.workflow==="momentum-close-cn-long.yml" &&
        t.times["Asia/Shanghai"]?.[0]==="16:30") t.times["Asia/Shanghai"][0]="16:15";
    local(t.calendar,0);
    for (const [zone,times] of Object.entries(t.times)) {
      local(zone,0);
      if (!Array.isArray(times) || !times.length || new Set(times).size !== times.length ||
          !times.every(time=>typeof time === "string" && /^([01]\d|2[0-3]):[0-5][05]$/.test(time)))
        throw Error("Invalid slot: " + t.id);
    }
    // Only admit multiple operations on a workflow when wall slots cannot overlap.
    const peers = routes.get(route) || [];
    const singleZone = x => Object.keys(x.times).length === 1 && Array.isArray(x.times[x.calendar]);
    for (const other of peers) {
      if (!singleZone(t) || !singleZone(other) || t.calendar !== other.calendar ||
          t.times[t.calendar].some(s=>other.times[t.calendar].includes(s)) || t.title === other.title)
        throw Error("Conflicting workflow slots: "+t.id);
    }
    const list = (v,valid) => v===undefined || (Array.isArray(v) && v.length && v.every(valid));
    if (!list(t.dates,d=>typeof d==="string" && /^\d{4}-\d{2}-\d{2}$/.test(d) &&
         new Date(d+"T00:00:00Z").toISOString().slice(0,10)===d) ||
        !list(t.monthDays,n=>Number.isInteger(n) && n>=1 && n<=31) ||
        !Number.isInteger(t.offset ?? 0) || (t.offset ?? 0)<0 || (t.offset ?? 0)>4 ||
        !Number.isInteger(t.grace ?? 0) || (t.grace ?? 0)<0 || (t.grace ?? 0)>4)
      throw Error("Invalid calendar restriction: "+t.id);
    ids.add(t.id); routes.set(route,[...peers,t]);
  }
  return tasks;
}

function wallTime(parts) {
  return Date.UTC(+parts.year, +parts.month-1, +parts.day, +parts.hour, +parts.minute);
}

function firstWallTime(zone, parts, stamp) {
  const previous = stamp - 3*60*MINUTE;
  const wall = wallTime(parts);
  const rollback = wallTime(local(zone,previous)) - previous - (wall - stamp);
  // When clocks roll back, run on the first occurrence of the configured wall time.
  return rollback <= 0 || wallTime(local(zone,stamp-rollback)) !== wall;
}

export function plan(task, stamp) {
  if (!task.enabled || !Number.isSafeInteger(stamp) || stamp % (5*MINUTE)) return null;
  const d = local(task.calendar, stamp);
  if (!task.days.includes(d.weekday)) return null;
  if (!Object.entries(task.times).some(([zone,times]) => {
    const wall = local(zone,stamp);
    return times.includes(wall.hour + ":" + wall.minute) && firstWallTime(zone,wall,stamp);
  })) return null;
  const date = [d.year,d.month,d.day].join("-");
  if (task.dates && !task.dates.includes(date)) return null;
  if (task.monthDays && !task.monthDays.includes(+d.day)) return null;
  const slot = new Date(stamp + (task.offset || 0)*MINUTE).toISOString().replace(".000Z","Z");
  const expand = v => typeof v === "string" ? v.replaceAll("{slot}",slot).replaceAll("{date}",date) : v;
  const inputs = Object.fromEntries(Object.entries(task.inputs).map(([k,v])=>[k,expand(v)]));
  return {id:task.id+"-"+stamp, task:task.id, stamp, slot, date, title:expand(task.title), inputs};
}

export function admit(event, env, now) {
  const {task,stamp,role} = event.payload;
  const def = registry(env.TASK_REGISTRY,env.TASK_REGISTRY_EXTRA).find(t=>t.id===task);
  const item = def && plan(def,stamp);
  const prefix = role===undefined ? "" : role+"-";
  if (!Number.isFinite(now) || !item || ![undefined,"takeover","review","recheck","claim"].includes(role) ||
      prefix+item.id!==event.instanceId || now<stamp || now>=stamp+9*MINUTE)
    throw Error("Unknown, disabled or expired task slot");
  return {def,item};
}

// Don't leak a Workflow instance stub or return an RPC-bound status to a caller.
function dispose(value) {
  value?.[Symbol.dispose]?.();
}
export async function slotState(binding,id) {
  const instance = await binding.get(id);
  try {
    const state = await instance.status();
    try {
      return {status:state.status,output:state.output==null ? null : JSON.parse(JSON.stringify(state.output))};
    } finally { dispose(state); }
  } finally { dispose(instance); }
}
export async function reserve(binding,id,params) {
  const instance = await binding.create({id,params});
  dispose(instance);
}
const pending = state => ["queued","running","waiting"].includes(state.status);

export function unsent(state,item,definition) {
  const o = state.output;
  return state.status==="complete" && o?.id===item.id && o.definition===definition &&
    o.conclusion==="failure" && o.dispatch==="not_sent" &&
    ["original_lookup","last_lookup"].includes(o.phase) && o.retryable===true;
}

function inspect(state,item,definition,mode,via) {
  const {id} = item;
  const extra = via ? {via} : {};
  if (pending(state) && mode!=="audit-final")
    return {id,mode,result:mode==="audit" ? "pending" : state.status,status:state.status,...extra};
  const output = state.output;
  const positive = value => Number.isSafeInteger(value) && value>0;
  if (state.status!=="complete" || output?.id!==id || output?.conclusion!=="success" ||
      output.job!==definition.job || !positive(output.run_id) || !positive(output.run_attempt) ||
      !positive(output.job_id) || (definition.id==="microcap-open-notice" && !positive(output.watch_id)))
    throw Error(id+" needs review: "+state.status+(via ? " ("+via+")" : ""));
  const {run_id,run_attempt,job,job_id,watch_id,delivery} = output;
  return {id,mode,result:"github_success",run_id,run_attempt,job,job_id,...extra,...(watch_id ? {watch_id,delivery} : {})};
}

async function ensure(binding,item,mode,definition) {
  const {id,task,stamp} = item;
  const audit = mode.startsWith("audit");
  const params = {task,stamp,definition:await definitionFingerprint(definition)};
  if (!audit) {
    try {
      await reserve(binding,id,params);
      return {id,mode,result:"created"};
    } catch {
      // Never replace the original. A duplicate and a lost acknowledgement both require a status read.
    }
  }
  const state = await slotState(binding,id);
  const role = unsent(state,item,params.definition) ? "takeover" :
    state.status==="errored" ? "review" : null;
  if (!role || mode==="primary") return inspect(state,item,definition,mode);
  const alternate = role+"-"+id;
  if (!audit) {
    try {
      await reserve(binding,alternate,{...params,role});
      if (role==="review") return {id,mode,result:"failed",reason:"Existing slot is errored; read-only reconciliation started"};
      return {id,mode,result:"created",via:alternate};
    } catch {
      // Repeated +2/+7 ticks use one deterministic recovery ID; a failed recovery is never replaced.
    }
  }
  let recovery;
  try { recovery = await slotState(binding,alternate); }
  catch { throw Error("Existing slot is "+state.status+"; "+role+" status unknown"); }
  // An accepted POST can become visible only after the first review failed.
  // A distinct later reader has no authority to post or replace the claim.
  if (recovery.status==="errored" && (audit || mode==="rescue-late")) {
    const later = "recheck-"+id;
    if (!audit) {
      try {
        await reserve(binding,later,{...params,role:"recheck"});
        return {id,mode,result:"failed",reason:"Second read-only reconciliation started"};
      } catch { /* Verify a prior receipt, including lost create acknowledgements. */ }
    }
    return inspect(await slotState(binding,later),item,definition,mode,later);
  }
  if (role==="review" && recovery.status!=="complete")
    throw Error("Existing slot is errored; read-only reconciliation "+recovery.status);
  return inspect(recovery,item,definition,mode,alternate);
}

export async function fingerprint(tasks) {
  const bytes = new TextEncoder().encode(JSON.stringify(tasks));
  const data = await crypto.subtle.digest("SHA-256",bytes);
  return Array.from(new Uint8Array(data),x=>x.toString(16).padStart(2,"0")).join("");
}

function ordered(value) {
  if (Array.isArray(value)) return value.map(ordered);
  if (!record(value)) return value;
  return Object.fromEntries(Object.keys(value).sort().map(key => [key,ordered(value[key])]));
}

export function definitionFingerprint(task) {
  return fingerprint(ordered(task));
}

// A primary-only ten-minute pulse lets the independent recovery clock detect a missing
// primary even on non-business days. The probe cannot enter the dispatch path.
export async function pulse(binding,tasks,stamp,check) {
  const id="pulse-"+stamp;
  const hash=await fingerprint(tasks);
  if (!check) {
    try {
      await reserve(binding,id,{pulse:stamp});
      return {id,mode:"pulse",result:"created"};
    } catch (error) {
      const status=await slotState(binding,id);
      if (!["queued","running","complete"].includes(status.status)) throw error;
      return {id,mode:"pulse",result:status.status};
    }
  }
  const state=await slotState(binding,id);
  if (state.status!=="complete" || state.output?.pulse!==stamp || state.output?.hash!==hash)
    throw Error("Missing primary or mismatched registry: "+id);
  return {id,mode:"pulse",result:"healthy"};
}

export function earlySlotId(stamp) {
  if (!Number.isSafeInteger(stamp) || stamp%MINUTE || stamp<Date.parse("2026-12-22T00:00:00Z")) return null;
  const time=new Date(stamp);
  if ([0,6].includes(time.getUTCDay()) ||
      !["08:45","09:00","09:30","10:00","10:30","11:00","11:30","12:00"].includes(time.toISOString().slice(11,16)))
    return null;
  return "cn-early-"+stamp;
}

export async function ensureEarly(binding,stamp,mode) {
  const id=earlySlotId(stamp);
  if (!id) throw Error("Unknown early slot");
  try {
    await reserve(binding,id,{earlyStamp:stamp});
    return {id,mode,result:"created"};
  } catch {
    const state=await slotState(binding,id);
    if (pending(state) || (state.status==="complete" && state.output?.id===id))
      return {id,mode,result:state.status};
    throw Error("Check existing early slot "+id+" "+state.status);
  }
}

export async function tick(env, schedule, secondary, now = Date.now(), retainFailures = false) {
  const clock = new Date(schedule?.scheduledTime).getTime();
  const offset = secondary ? 2 : 0;
  if (schedule?.cron !== (secondary ? SECONDARY : PRIMARY) || !Number.isFinite(clock) ||
      clock % (5*MINUTE) !== offset*MINUTE || now < clock || now >= clock+5*MINUTE)
    throw Error("Invalid or stale clock event");
  const tasks = registry(env.TASK_REGISTRY,env.TASK_REGISTRY_EXTRA);
  const work = [];
  function start(id, mode, promise) {
    work.push(promise.catch(error => failure(id,mode,error)));
  }
  for (const task of tasks) {
    for (const [lag,mode] of secondary ? [[2,"rescue"],[7,"rescue-late"],[27,"audit"],[37,"audit-final"]] : [[0,"primary"]]) {
      const item = plan(task,clock-lag*MINUTE);
      if (item && (mode.startsWith("audit") || now < item.stamp + 9*MINUTE))
        start(item.id,mode,ensure(env.TASK_SLOT,item,mode,task));
    }
  }
  // Both clocks reserve one durable dispatch. The secondary has no GitHub credential.
  for (const lag of secondary ? [2,7] : [0]) {
    const stamp=clock-lag*MINUTE;
    const id=earlySlotId(stamp);
    if (id && now<stamp+9*MINUTE) {
      const mode=lag ? "rescue" : "primary";
      start(id,mode,ensureEarly(env.TASK_SLOT,stamp,mode));
    }
  }
  const probe = clock - (secondary ? 2 : 0)*MINUTE;
  if (probe % (10*MINUTE)===0)
    start("pulse-"+probe,"pulse",pulse(env.TASK_SLOT,tasks,probe,secondary));
  const rows = await Promise.all(work);
  if (!retainFailures) requireHealthy(rows);
  return rows;
}

function failure(id, mode, error) {
  return {id,mode,result:"failed",reason:String(error?.message ?? error).slice(0,240)};
}

export function requireHealthy(rows) {
  const failed = rows.filter(row => row.result === "failed");
  if (failed.length) throw Error(failed.map(row => row.id+": "+row.reason).join(", "));
}

async function retainAudit(binding, stamp, rows) {
  const id = "audit-"+stamp;
  try {
    await reserve(binding,id,{stamp,rows});
  } catch (err) {
    // Lost acknowledgement or repeated cron event. Keep the first durable receipt.
    let known;
    try {
      known = await slotState(binding,id);
    } catch {
      throw err;
    }
    if (known.status==="complete") {
      if (known.output?.stamp!==stamp || !Array.isArray(known.output?.rows) || !known.output.rows.length)
        throw Error("Incomplete audit "+id);
      requireHealthy(known.output.rows);
    } else if (!pending(known)) throw err;
  }
}

export function routeClock(legacy, secondary=false) {
  return async (controller,env,ctx) => {
    if (controller.cron !== (secondary ? SECONDARY : PRIMARY)) {
      if (secondary) throw Error("Unexpected recovery clock");
      return legacy.scheduled(controller,env,ctx);
    }
    const offset = secondary ? 2*MINUTE : 0;
    const stamp = Math.floor((controller.scheduledTime-offset)/(5*MINUTE))*5*MINUTE + offset;
    const utc = new Date(stamp).toISOString().slice(11,16);
    const work = tick(env,{cron:controller.cron,scheduledTime:stamp},secondary,Date.now(),true)
      .catch(error=>[failure("clock-"+stamp,"clock",error)]);
    ctx.waitUntil(work.then(async rows=>{
      if (rows.length) console.log(JSON.stringify({clock:secondary?"recovery":"primary",stamp,rows}));
      if (secondary && rows.length) await retainAudit(env.RECOVERY_CLOCK,stamp,rows);
      requireHealthy(rows);
    }));
    if (!secondary && utc==="06:50" && ![0,6].includes(new Date(stamp).getUTCDay())) return legacy.scheduled({cron:PRIMARY, scheduledTime:stamp},env,ctx);
    if (!secondary && (utc==="23:30" || utc==="01:00")) {
      return legacy.scheduled({
        cron:utc==="23:30"?"30 23 * * *":"0 1 * * *",scheduledTime:stamp,
        noRetry:()=>controller.noRetry()
      },env,ctx);
    }
  };
}
