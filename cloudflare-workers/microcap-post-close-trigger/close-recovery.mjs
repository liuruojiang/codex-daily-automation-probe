// Read-only reconciliation except for a single, non-retried workflow dispatch per key.
// The workflow owns the trading calendar, receipt/SMTP checks and final admission.
import {readResponse} from "./clock-requests.mjs";
import {plan, registry, reserve, slotState, PRIMARY} from "./task-clock.mjs";

// The scheduler only reserves a durable instance. GitHub reads and dispatches
// use that instance's budget, separate from the normal clock and its pulse.
export function closeScanId(stamp) {
  return Number.isSafeInteger(stamp) && stamp>0 && stamp%900000===300000
    ? "close-scan-"+stamp : null;
}
async function startScan(binding,stamp,id) {
  try { await reserve(binding,id,{closeScan:stamp}); }
  catch (error) {
    const state=await slotState(binding,id);
    if (!["queued","running","complete"].includes(state.status)) throw error;
  }
}
export function withCloseScan(original) {
  return (c,env,ctx)=>{
    const result=original(c,env,ctx);
    const stamp=Math.floor(c.scheduledTime/300000)*300000;
    const id=closeScanId(stamp);
    if (c.cron===PRIMARY && id && env.TASK_REGISTRY && env.TASK_SLOT)
      ctx.waitUntil(startScan(env.TASK_SLOT,stamp,id).catch(()=>{
        console.error(JSON.stringify({event:"close_scan_reservation_failed",stamp}));
      }));
    return result;
  };
}

const OWNER = "liuruojiang", REPO = OWNER + "/multi-asset-allocation", REPO_ID = 1475146168;
const API = "https://api.github.com/repos/" + REPO + "/actions/";
const MINUTE = 60_000, DAY = 86400000, LIMIT = 40;
const KEYS = ["abc","us-long","cn-long","subd-cn","usma"];
const id = n => Number.isSafeInteger(n) && n > 0;
const sha = v => typeof v === "string" && /^[0-9a-f]{40}$/.test(v);
const iso = t => new Date(t).toISOString().replace(".000Z","Z");

function marketClock(key, stamp) {
  const timeZone = ["cn-long","subd-cn"].includes(key) ? "Asia/Shanghai" : "America/New_York";
  const fmt = new Intl.DateTimeFormat("en-US", {timeZone,year:"numeric",month:"2-digit",
    day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
  const p = Object.fromEntries(fmt.formatToParts(stamp).map(({type,value}) => [type,value]));
  return {midnight:Date.parse([p.year,p.month,p.day].join("-")+"T00:00:00Z"), time:p.hour+":"+p.minute};
}

function owned(run, workflow) {
  return id(run?.id) && run.repository?.full_name === REPO && run.repository.private === true &&
    run.repository.id === REPO_ID && run.head_repository?.id === REPO_ID &&
    run.head_repository.full_name === REPO && run.head_branch === "main" && sha(run.head_sha) &&
    run.event === "workflow_dispatch" && run.actor?.login === OWNER && run.triggering_actor?.login === OWNER &&
    [".github/workflows/"+workflow, ".github/workflows/"+workflow+"@refs/heads/main"].includes(run.path) &&
    Number.isFinite(Date.parse(run.created_at)) && typeof run.display_title === "string";
}

function validArtifact(row, name, now) {
  const ref = row.workflow_run;
  return row.name === name && row.expired === false && Date.parse(row.expires_at) > now &&
    id(row.size_in_bytes) && /^sha256:[0-9a-f]{64}$/.test(row.digest) &&
    id(ref?.id) && ref.repository_id === REPO_ID && ref.head_repository_id === REPO_ID &&
    ref.head_branch === "main" && sha(ref.head_sha);
}

function markerRuns(rows, runs, key, day) {
  const ids = new Map();
  for (const row of rows) {
    const run = runs.get(row.workflow_run.id);
    if (!run || run.head_sha !== row.workflow_run.head_sha) continue;
    if (run.inputs?.date && run.inputs.date !== day) continue;
    if (run.display_title.startsWith("Close recovery ") &&
        !run.display_title.startsWith("Close recovery "+key+" "+day+" · ")) continue;
    ids.set(run.id,run);
  }
  return [...ids.values()].sort((a,b)=>Date.parse(a.created_at)-Date.parse(b.created_at) || a.id-b.id);
}

function started(run) {
  return Math.max(Date.parse(run.created_at), Date.parse(run.run_started_at) || 0);
}

// This is a probe frequency, not permission to send. Holidays and early closes
// remain the responsibility of the strategy's original exchange calendar.
function nextClosePassed(key, day, time, stamp, age) {
  const start=Date.parse(day);
  if (key==="us-long") return stamp>=start+2*DAY;  // also bound to the UTC BTC day
  const close=key==="cn-long" || key==="subd-cn" ? "15:30" : "16:30";
  for (let i=1;i<=age;i++) {
    const weekday=new Date(start+i*DAY).getUTCDay();
    if (weekday!==0 && weekday!==6 && (i<age || time>=close)) return true;
  }
  return false;
}

async function deferred(key, day, age, time, due, runs, stamp, preview) {
  if (key==="usma" && age===0 && time<"21:30") return true;
  const prefix = "Close recovery "+key+" "+day+" · ";
  const attempts = runs.filter(run=>run.display_title.startsWith(prefix));
  const recent = [...due,...attempts].sort((a,b)=>started(b)-started(a))[0];
  // A different day's recovery must not consume ABC's remaining provider quota.
  const last = Math.max(started(recent), ...runs.filter(r=>r.display_title.startsWith("Close recovery "+key+" ")).map(started));
  if (stamp-last < (key==="abc" ? 65 : 30)*MINUTE) return true;
  if (!nextClosePassed(key,day,time,stamp,age)) {
    // A Friday ticket remains live through the weekend, at lower frequency.
    return age>=2 && stamp-started(recent)<180*MINUTE;
  }
  if (!attempts.length || stamp-started(recent)>=DAY) return false;
  // Never infer the trading date of a preview from its creation time.
  const evidence=runs.filter(r=>r.status==="completed" && r.conclusion==="success" &&
    started(r)>started(recent) && !r.display_title.startsWith("Close recovery "));
  if (evidence.some(r=>r.head_sha!==recent.head_sha ||
      (r.inputs?.date===day && /preview/i.test(r.display_title)))) return false;
  if (key==="abc" || key==="usma") {
    const success=evidence.filter(r=>!r.inputs?.date && /preview/i.test(r.display_title))
      .sort((a,b)=>started(b)-started(a))[0];
    if (success && await preview(success,day)) return false;
  }
  return true;
}

export async function recoverCloses(env,stamp,request=fetch,now=Date.now()) {
  const stats = {status:"idle",calls:0,checked:0,due:0,paid:0,unpaid:0,busy:0,deferred:0,
                 dispatched:0,unknown:0,errors:0,limited:0};
  if (!Number.isSafeInteger(stamp) || stamp% (15*MINUTE)!==5*MINUTE ||
      !Number.isSafeInteger(now) || now<stamp || now>=stamp+5*MINUTE ||
      !env?.ASHARE_GITHUB_TOKEN) return {...stats,status:"skipped"};
  const headers = {Accept:"application/vnd.github+json", "Content-Type":"application/json",
    Authorization:"Bearer "+env.ASHARE_GITHUB_TOKEN, "User-Agent":"registered-clock",
    "X-GitHub-Api-Version":"2026-03-10"};
  async function call(path,body) {
    if (stats.calls>=LIMIT) { stats.limited++; throw Error("budget"); }
    stats.calls++;
    const options = body ? {method:"POST",body:JSON.stringify(body)} : {method:"GET"};
    return readResponse(request,API+path,{headers,...options});
  }
  async function list(path, field) {
    const rows=[], ids=new Set();
    let total;
    for (let page=1; total===undefined || rows.length<total; page++) {
      const res=await call(path+(path.includes("?")?"&":"?")+"per_page=100&page="+page);
      if (res.status!==200) throw Error("lookup");
      const data=await res.json(), count=data.total_count, chunk=data[field];
      if (!Number.isSafeInteger(count) || count<0 || count>=1000 || !Array.isArray(chunk) ||
          (total!==undefined && count!==total) || chunk.length!==Math.min(100,count-rows.length))
        throw Error("incomplete");
      total=count;
      for (const row of chunk) {
        if (!id(row?.id) || ids.has(row.id)) throw Error("invalid row");
        ids.add(row.id);
        rows.push(row);
      }
    }
    return rows;
  }
  async function markers(kind,key,day) {
    const name="close-"+kind+"-v1-"+key+"-"+day;
    const items=await list("artifacts?name="+name,"artifacts");
    return items.filter(row=>validArtifact(row,name,now));
  }
  const turn=Math.floor(stamp/(15*MINUTE));
  async function scan(key,tasks) {
    const workflow=key==="usma" ? "usma-close-daily-mail.yml" : "momentum-close-"+key+".yml";
    const task=tasks?.find(t=>t.id===(key==="usma" ? "us-close-mail" : "mom-"+key));
    if (tasks && (!task?.enabled || task.target!=="allocation" || task.workflow!==workflow)) return;
    const {midnight,time}=marketClock(key,stamp);
    const candidates=[];
    // Spring Festival can leave the last Chinese close current for eleven days.
    const rotation = key==="cn-long" || key==="subd-cn" ? 13 : 6;
    for (const age of [0,1,2+turn%rotation]) {
      const day=iso(midnight-age*DAY).slice(0,10);
      const due=await markers("due",key,day);
      stats.checked++;
      if (due.length) candidates.push({age,day,due,paid:await markers("paid",key,day)});
    }
    if (!candidates.length) return;
    // One shared run index validates both marker kinds and includes recovery attempts
    // which did not reach the marker step. Truncation cannot authorize a dispatch.
    const route="workflows/"+workflow;
    const since=Math.min(stamp-26*3600000,Date.parse(candidates.at(-1).day));
    const rows=await list(route+"/runs?event=workflow_dispatch&branch=main&created="+
                          encodeURIComponent(">="+iso(since)),"workflow_runs");
    const valid=rows.filter(r=>owned(r,workflow));
    const runs=new Map(valid.map(r=>[r.id,r]));
    const waiting=[], busy=rows.some(r=>r.status!=="completed");
    const previews=new Map();
    async function preview(run,day) {
      if (!previews.has(run.id))
        previews.set(run.id,await list("runs/"+run.id+"/artifacts","artifacts"));
      const name=key==="abc" ? "abc-tiingo-"+day+"-false-"+run.head_sha :
        "usma-daily-report-"+day+"-"+run.run_attempt;
      return previews.get(run.id).some(a=>validArtifact(a,name,now) &&
        a.workflow_run.id===run.id && a.workflow_run.head_sha===run.head_sha);
    }
    for (const {age,day,due,paid} of candidates) {
      const sources=markerRuns(due,runs,key,day);
      if (!sources.length) { stats.errors++; continue; }
      stats.due++;
      if (markerRuns(paid,runs,key,day).length) { stats.paid++; continue; }
      stats.unpaid++;
      if (busy) { stats.busy++; continue; }
      if (await deferred(key,day,age,time,sources,valid,stamp,preview)) stats.deferred++;
      else waiting.push({day,source:sources[0]});
    }
    if (!waiting.length) return;
    // Give the shared clock, including its secondary takeover, the surrounding slot.
    if (task) for (let lag=-10; lag<=20; lag+=5) {
      if (plan(task,stamp+lag*MINUTE)) { stats.deferred++; return; }
    }
    const {day,source}=waiting[0];
    if (stats.calls>=LIMIT) { stats.limited++; return; }
    try {
      const reply=await call(route+"/dispatches",{ref:"main",inputs:{date:day,deliver:true,
        external_slot:iso(stamp), recovery_run:String(source.id)}});
      if (reply.status===204 || (reply.status===200 && id((await reply.json())?.workflow_run_id))) stats.dispatched++;
      else if (reply.status>=400 && reply.status<500) stats.errors++;
      else stats.unknown++;
    } catch { stats.unknown++; } // Never retry an ambiguous write in the same scan.
  }
  try {
    const tasks=env.TASK_REGISTRY===undefined ? undefined : registry(env.TASK_REGISTRY,env.TASK_REGISTRY_EXTRA);
    const keys=KEYS.map((_,i)=>KEYS[(i+turn)%KEYS.length]);
    // Keep headroom for the primary clock under the six-connection Worker limit.
    async function lane() {
      while (keys.length) {
        const key=keys.shift();
        try { await scan(key,tasks); } catch { stats.errors++; }
      }
    }
    await Promise.all([lane(),lane(),lane()]);
  } catch { stats.errors++; }
  stats.status=stats.errors || stats.unknown || stats.limited ? "partial" :
    stats.dispatched ? "dispatched" : stats.unpaid ? "pending" : "idle";
  return stats;
}
