import assert from "node:assert/strict";
import {test} from "node:test";
import {generateKeyPairSync} from "node:crypto";
import {readResponse} from "./clock-requests.mjs";
import {executeSlot} from "./task-dispatch.mjs";
import {SECONDARY,PRIMARY,definitionFingerprint,plan,routeClock,slotState,targets,tick} from "./task-clock.mjs";

const stamp=Date.parse("2026-12-16T07:30:00Z"), minute=60000;
const task={id:"microcap-open-notice",target:"allocation",workflow:"microcap-open-notice.yml",enabled:true,
  title:"Microcap selection notice · {slot}",job:"notice",calendar:"Asia/Shanghai",days:["Wed"],
  times:{"Asia/Shanghai":["15:30"]},inputs:{date:"{date}",external_slot:"{slot}"}};
const definition=await definitionFingerprint(task);
const item=plan(task,stamp);
const primary={instanceId:item.id,payload:{task:item.task,stamp,definition},timestamp:new Date(stamp)};
const pulse={instanceId:"pulse-"+stamp,payload:{pulse:stamp}};
const step={do:async(_,options,fn)=>fn(),sleep:async()=>{}};
const queued={status:"queued"};
const run={id:222,actor:{login:"liuruojiang"},triggering_actor:{login:"liuruojiang"},head_repository:{full_name:targets.get(task.target)[0]},event:"workflow_dispatch",head_branch:"main",display_title:item.title,created_at:item.slot,
  path:".github/workflows/"+task.workflow,status:"completed",conclusion:"success",run_attempt:1,
  head_sha:"a".repeat(40),repository:{full_name:targets.get(task.target)[0]}};
const jobs=(sent,saved=sent,verified=sent)=>({total_count:1,jobs:[{id:333,name:task.job,run_id:222,run_attempt:1,head_sha:run.head_sha,
  status:"completed",conclusion:"success",steps:[
    {name:"Notify the existing A-share mailbox",status:"completed",conclusion:sent?"success":"skipped"},
    {name:"Preserve SMTP acceptance",status:"completed",conclusion:saved?"success":"skipped"},
    {name:"Verify exact Gmail receipt",status:"completed",conclusion:verified?"success":"skipped"}]}]});
const artifacts=(...names)=>({total_count:names.length,artifacts:names.map((name,index)=>({
  name,id:444+index,workflow_run:{id:run.id,head_sha:run.head_sha},expired:false,size_in_bytes:300
}))});
const watch="micro-open-watch-222-1", intent="micro-open-notice-2026-12-16-ready-intent";
const smtp=intent.replace("intent","smtp");
const runs=(...rows)=>({total_count:rows.length,workflow_runs:rows});
const send=(queue,calls)=>async(url,opts)=>{
  calls.push([new URL(url).pathname,opts.method||"GET",opts.body]);
  assert.equal(opts.redirect,"manual");
  const value=queue.shift();
  if (value instanceof Error) throw value;
  if (typeof value==="number") return new Response("bad",{status:value});
  return Response.json(value);
};
function fixture(){
  const records=new Map(),events=new Map();
  const env={TASK_REGISTRY:JSON.stringify([task]),ASHARE_GITHUB_TOKEN:"test",
    TASK_SLOT:{
      async create({id,params}){
        if(records.has(id)) throw Error("exists");
        records.set(id,queued);
        events.set(id,{instanceId:id,payload:params,timestamp:new Date(stamp+2*minute)});
      },
      async get(id) {
        if (!records.has(id)) throw Error("missing");
        return {status:async()=>records.get(id)};
      }
    }};
  const at=(lag,retain=true)=>tick(env,{cron:lag?SECONDARY:PRIMARY,scheduledTime:stamp+lag*minute},!!lag,stamp+lag*minute,retain);
  return {env,events,records,at};
}

test("15s deadline stays live for the body and is cleared for success, bad status, JSON error and abort",async t=>{
  const timers=new Map(),signals=[];
  let started=0,canceled=0;
  t.mock.method(globalThis,"setTimeout",(fn,ms)=>{assert.equal(ms,15000);timers.set(++started,fn);return started;});
  t.mock.method(globalThis,"clearTimeout",id=>assert.ok(timers.delete(id)));
  const invoke=body=>readResponse(async(_,opts)=>{
    signals.push(opts.signal);
    return body(opts.signal);
  },"https://example.invalid");
  await invoke(()=>Response.json({ok:true}));
  await invoke(()=>new Response(new ReadableStream({cancel:()=>canceled++}),{status:520}));
  await assert.rejects(invoke(()=>new Response("{bad")),/Invalid response/);
  await assert.rejects(invoke(()=>{throw new TypeError("network")}),/Network/);
  await assert.rejects(invoke(signal=>({ok:true,status:200,json:async()=>{
    assert.equal(timers.size,1);
    timers.get(started)();
    assert.equal(signal.aborted,true);
    throw new DOMException("Aborted","AbortError");
  }})),/timed out/);
  assert.equal(canceled,1);
  assert.deepEqual(signals.map(s=>s.aborted),[false,false,false,false,true]);
  assert.equal(timers.size,0);
});

test("dispose both RPC handles even on a failed read; do not swallow errors",async()=>{
  let count=0;
  const dispose=()=>count++;
  const binding={get:async id=>({[Symbol.dispose]:dispose,status:async()=>{
    if (id==="bad") throw Error("rpc");
    return {[Symbol.dispose]:dispose,status:"complete",output:{ok:true}};
  }})};
  assert.equal((await slotState(binding,"good")).output.ok,true);
  await assert.rejects(slotState(binding,"bad"),/rpc/);
  assert.equal(count,3);
});

const app=JSON.stringify({id:1,installation:2,repo:"dummy/empty",
  key:generateKeyPairSync("rsa",{modulusLength:2048}).privateKey.export({type:"pkcs8",format:"der"}).toString("base64")});
const defs=Array.from({length:17},(_,i)=>({...task,id:"task-"+i,workflow:"wf-"+i+".yml",target:i===0?"monthly":"allocation"}));
for (const i of [3,5]) defs.push({...defs[i],id:"peer-"+i,title:"Peer {slot}",times:{"Asia/Shanghai":["15:40"]}});
async function probe(behavior,summary){
  const env={TASK_REGISTRY:JSON.stringify(defs),MONTHLY_CLOCK_APP:app,ASHARE_GITHUB_TOKEN:"test"};
  const seen=summary.seen={};
  let active=0;
  summary.calls=summary.peak=0;
  const request=async(url,opts)=>{
    const target=url.split("/").pop();
    const attempt=seen[target]=(seen[target]||0)+1;
    summary.calls++;
    summary.peak=Math.max(summary.peak,++active);
    try {
      await Promise.resolve();
      const code=behavior(target,attempt);
      if (code==="timeout") throw new DOMException("timeout","TimeoutError");
      if (code) return new Response("no",{status:code});
      if (target==="access_tokens") return Response.json({repositories:[{full_name:"dummy/empty"}],permissions:{actions:"write"},token:"test"});
      return Response.json({state:"active",path:".github/workflows/"+target});
    } finally { active--; }
  };
  return executeSlot(pulse,env,step,request);
}
test("19 tasks, 17 endpoints, one auth. 520 and timeouts only retry failed targets",async()=>{
  const s={};
  const r=await probe((t,n)=>t==="wf-4.yml"?[520,"timeout"][n-1]:t==="wf-7.yml"&&n===1?"timeout":0,s);
  assert.equal(s.calls,21); assert.equal(s.seen.access_tokens,1); assert.equal(s.seen["wf-3.yml"],1);
  assert.ok(s.peak<=4);
  assert.equal(r.count,19);
  assert.equal(r.targets,17);
  assert.deepEqual(r.rounds.map(p=>p.calls),[18,2,1]);
  assert.equal(r.rounds[0].rows.flatMap(x=>x.ids).length,19);
});
test("auth failure retries separately, 403 never retries, global exhaustion preserves every previous outcome",async t=>{
  const logged=[];
  t.mock.method(console,"error",v=>logged.push(JSON.parse(v)));
  const s={};
  const recovered=await probe((target,n)=>target==="access_tokens" && n===1?520:0,s);
  assert.equal(recovered.calls,19);
  await assert.rejects(probe(target=>target==="wf-3.yml"?403:0,s),/task-3/);
  assert.equal(s.calls,18);
  assert.equal(s.seen["wf-3.yml"],1);
  await assert.rejects(probe(target=>target==="access_tokens" ? 0 : 520,s),/budget exhausted/);
  assert.equal(s.calls,50);
  assert.equal(s.seen.access_tokens,3);
  assert.deepEqual(logged.at(-1).rounds.map(p=>p.calls),[18,18,14]);
  assert.equal(logged.at(-1).rounds[2].rows.length,17);
  assert.equal(logged.at(-1).rounds[2].rows.filter(r=>r.reason.includes("budget")).length,4);
});

test("simultaneous clocks, second preflight timeout, +2 and +7 use one takeover and one POST; preserve exact slot",async t=>{
  t.mock.method(console,"error",()=>{});
  const {env,records,events,at}=fixture();
  await Promise.all([at(0),at(2),at(2)]);
  assert.equal([...events.values()].filter(e=>e.payload.task===task.id).length,1);
  const calls=[];
  const original=await executeSlot(primary,env,step,send([runs(),new DOMException("timeout","TimeoutError")],calls),()=>stamp);
  assert.equal(original.phase,"last_lookup"); assert.equal(original.dispatch,"not_sent");
  records.set(item.id,{status:"complete",output:original});
  await Promise.all([at(2),at(7),at(7)]);
  const takeover="takeover-"+item.id;
  assert.equal(events.size,3); // pulse, original, recovery
  const complete=await executeSlot(events.get(takeover),env,step,
    send([runs(),runs(),{workflow_run_id:222},run,jobs(true),artifacts(watch,intent,smtp)],calls),()=>stamp+7*minute);
  records.set(takeover,{status:"complete",output:complete});
  const posted=calls.filter(([,method])=>method==="POST");
  assert.equal(posted.length,1);
  assert.deepEqual(JSON.parse(posted[0][2]).inputs,item.inputs);
  assert.equal(complete.watch_id,444);
  for (const lag of [7,27,37]) assert.equal((await at(lag)).find(r=>r.id===item.id).result,"github_success");
  // A restarted write step sees stale GETs. The immutable claim prevents a second POST.
  await executeSlot(events.get(takeover),env,step,
    send([runs(),runs(),runs(run),run,jobs(true),artifacts(watch,intent,smtp)],calls),()=>stamp+7*minute);
  assert.equal(calls.filter(([,method])=>method==="POST").length,1);
  assert.equal((await executeSlot(events.get("claim-"+item.id),env,step,send([],[]))).id,item.id);
});

test("notice distinguishes auxiliary conflict, inbox-only recovery, reused proof and watch-only; reject stale dispatch",async()=>{
  const {env}=fixture();
  const calls=[];
  const aux="micro-open-notice-2026-12-16-bao-conflict-"+"a".repeat(64);
  const verify=(job,...names)=>executeSlot(primary,env,step,send([runs(run),run,job,artifacts(watch,...names)],calls));
  assert.equal((await verify(jobs(true),intent,smtp,aux+"-intent",aux+"-smtp")).delivery,"smtp_and_inbox_checked");
  assert.equal((await verify(jobs(true,false),intent)).delivery,"existing_inbox_checked");
  assert.equal((await verify(jobs(false,false,true))).delivery,"prior_inbox_checked");
  assert.equal((await verify(jobs(false))).delivery,"watch_only");
  await assert.rejects(verify(jobs(true,false,false),intent),/Incomplete/);
  await assert.rejects(verify(jobs(true),aux+"-intent",aux+"-smtp"),/Incomplete/);
  for (const bad of [{actor:{}},{triggering_actor:{}},{head_repository:{}},{inputs:{mode:"probe"}},{event:"workflow_run"},{created_at:"2026-12-16T16:00:00Z"},{created_at:"2026-12-16T07:29:59Z"}])
    await assert.rejects(executeSlot(primary,env,step,send([runs({...run,...bad})],calls)),/identity/);
  assert.equal(calls.some(([,method])=>method==="POST"),false);
});
test("unknown write outcome starts only read-only reconciliation. Late run must match attempt and watch",async()=>{
  const {env,records,events,at}=fixture();
  const calls=[];
  await assert.rejects(executeSlot(primary,env,step,send([runs(),runs(),new Error("lost"),runs()],calls),()=>stamp),/No matching run/);
  records.set(item.id,{status:"errored"});
  await Promise.all([at(2),at(7)]);
  assert.equal(events.has("takeover-"+item.id),false);
  const review=events.get("review-"+item.id);
  const check=q=>executeSlot(review,env,step,send(q,calls),()=>stamp+7*minute);
  await assert.rejects(check([runs()]),/No matching/);
  await assert.rejects(check([runs(run),{...run,conclusion:"failure"}]),/finished/);
  await assert.rejects(check([runs(run),run,jobs(true),artifacts(watch,intent)]),/notice receipt/);
  await assert.rejects(check([runs(run),run,jobs(false),artifacts(watch+"-wrong")]),/notice watch/);
  const proof=await check([runs(run),run,jobs(false),artifacts(watch)]);
  records.set(review.instanceId,{status:"complete",output:proof});
  assert.equal((await at(27))[0].result,"github_success");
  assert.equal(calls.filter(([,method])=>method==="POST").length,1);
});
test("stale definition, active owner, failed recovery and deadline crossed during claim cannot dispatch",async t=>{
  t.mock.method(console,"error",()=>{});
  const {env,records,events,at}=fixture();
  const calls=[];
  const marker=await executeSlot(primary,env,step,send([520],calls),()=>stamp);
  records.set(item.id,{status:"complete",output:{...marker,definition:"stale"}});
  assert.equal((await at(2))[0].result,"failed");
  assert.equal(events.size,0);
  records.set(item.id,{status:"complete",output:marker});
  await at(2);
  const recovery=events.get("takeover-"+item.id);
  records.set(item.id,queued);
  await assert.rejects(executeSlot(recovery,env,step,send([],calls),()=>stamp+7*minute),/eligible/);
  records.set(item.id,{status:"complete",output:marker});
  const times=[stamp+8*minute,stamp+9*minute];
  await assert.rejects(executeSlot(recovery,env,step,send([runs(),runs()],calls),()=>times.shift()),/expired/);
  records.set(recovery.instanceId,{status:"errored"});
  assert.equal((await at(7))[0].result,"failed");
  records.set("recheck-"+item.id,{status:"errored"});
  for (const lag of [27,37]) assert.equal((await at(lag))[0].result,"failed");
  assert.equal(calls.some(([,method])=>method==="POST"),false);
});
test("duplicate audit cannot bury earlier failed rows in a complete receipt",async t=>{
  const {env,records}=fixture();
  const scheduledTime=stamp+27*minute;
  records.set(item.id,queued);
  env.RECOVERY_CLOCK={create:async()=>{throw Error("exists")},get:async()=>({status:async()=>({
    status:"complete",output:{stamp:scheduledTime,rows:[{id:item.id,result:"failed",reason:"original slot failure"}]}
  })})};
  t.mock.method(console,"log",()=>{});
  t.mock.method(Date,"now",()=>scheduledTime);
  const pending=[];
  await routeClock(null,true)({cron:SECONDARY,scheduledTime},env,{waitUntil:p=>pending.push(p)});
  await assert.rejects(pending[0],/original slot failure/);
});

test("late GitHub visibility after a lost primary or takeover response uses only a reader",async()=>{
  for (const takeover of [true,false]) {
    const {env,records,events,at}=fixture();
    const calls=[];
    records.set(item.id,takeover?{status:"complete",output:{id:item.id,definition,conclusion:"failure",dispatch:"not_sent",phase:"last_lookup",retryable:true}}:{status:"errored"});
    await at(2);
    records.set((takeover?"takeover-":"review-")+item.id,{status:"errored"});
    await at(7);
    const later=events.get("recheck-"+item.id);
    const proof=await executeSlot(later,env,step,send([runs(run),run,jobs(false),artifacts(watch)],calls),()=>stamp+7*minute);
    records.set(later.instanceId,{status:"complete",output:proof});
    assert.ok(calls.every(([,method])=>method==="GET"));
    assert.equal((await at(37))[0].result,"github_success");
  }
});

test("a cancellation failure cannot change the original HTTP result",async()=>{
  for (const status of [403,429,520]) {
    let cancelled=0;
    const response=await readResponse(async()=>new Response(new ReadableStream({
      cancel(){cancelled++;throw new TypeError("reset")}
    }),{status}),"https://example.invalid/");
    assert.equal(response.status,status);
    assert.equal(cancelled,1);
  }
});

test("an identity conflict or a denied lookup cannot become dispatchable on retry",async()=>{
  const retrying={...step,do:async(_,opts,fn)=>{
    for(let i=0;;i++){
      try{return await fn();}catch(err){if(i>=opts.retries.limit)throw err;}
    }
  }};
  for(const conflict of [403,runs({...run,actor:{login:"different"}}),runs(run,{...run,id:223})]){
    const {env,records}=fixture();
    const calls=[];
    const request=send([conflict,runs(),runs(),{workflow_run_id:222},run,jobs(false),artifacts(watch)],calls);
    await assert.rejects(executeSlot(primary,env,retrying,request,()=>stamp));
    assert.deepEqual(calls.map(c=>c[1]),["GET"]);
    assert.equal(records.has("claim-"+item.id),false);
  }
  for(const temporary of [520,429,408]){
    const {env,records,events,at}=fixture();
    const calls=[];
    records.set(item.id,{status:"complete",output:{id:item.id,definition,conclusion:"failure",dispatch:"not_sent",phase:"original_lookup",retryable:true}});
    await at(2);
    const request=send([temporary,runs(),runs(),{workflow_run_id:222},run,jobs(false),artifacts(watch)],calls);
    const proof=await executeSlot(events.get("takeover-"+item.id),env,retrying,request,()=>stamp+2*minute);
    assert.equal(proof.run_id,222);
    assert.equal(calls.filter(c=>c[1]==="POST").length,1);
  }
});
