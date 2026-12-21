import assert from "node:assert/strict";
import {test} from "node:test";
import {readFileSync} from "node:fs";
import {PRIMARY,SECONDARY,routeClock,fingerprint,definitionFingerprint,registry,plan,tick,targets} from "./task-clock.mjs";
import {executeSlot} from "./task-dispatch.mjs";

const stamp = Date.parse("2026-12-11T23:05:00Z");
const task = {id:"clock-one",enabled:true,target:"automation",workflow:"local-example.yml",job:"report",
  title:"Example {slot}",calendar:"America/New_York",days:["Fri"],
  times:{"Asia/Shanghai":["07:05"]},inputs:{date:"{date}",external_slot:"{slot}"}};
const other = {...task,id:"clock-two",workflow:"independent.yml",target:"allocation"};
const item = plan(task,stamp);
const event = {instanceId:item.id,payload:{task:task.id,stamp,definition:await definitionFingerprint(task)},timestamp:new Date(stamp)};
const env = {TASK_REGISTRY:JSON.stringify([task,other]),GITHUB_TOKEN:"test-only",TASK_SLOT:{create:async()=>({})}};
const run = {id:123,event:"workflow_dispatch",head_branch:"main",display_title:item.title,
  path:".github/workflows/"+task.workflow,created_at:item.slot,status:"completed",conclusion:"success",
  run_attempt:1,head_sha:"a".repeat(40),
  repository:{full_name:targets.get(task.target)[0]}};
const step = {do:(_,opts,fn)=>fn(), sleep:async()=>{}};
const get = rows => ({workflow_runs:rows,total_count:rows.length});
const job = {id:456,name:task.job,run_id:run.id,run_attempt:run.run_attempt,head_sha:run.head_sha,
  status:"completed",conclusion:"success"};
const jobs = (...rows) => ({jobs:rows,total_count:rows.length});
const send = (queue,methods=[],e=event,time=stamp,paths=[])=>executeSlot(e,env,step,async(url,opts)=>{
  assert.equal(opts.redirect,"manual");
  methods.push(opts.method||"GET");
  paths.push(new URL(url));
  const row=queue.shift();
  if (row instanceof Error) throw row;
  if (typeof row==="number") return {ok:row>=200 && row<300,status:row};
  return {ok:true,status:200,json:async()=>row};
},()=>time);
function clock(binding,lag) {
  const time = stamp+lag*60000;
  return tick({...env,TASK_SLOT:binding},{scheduledTime:time,cron:lag?SECONDARY:PRIMARY},Boolean(lag),time);
}

test("both schedules exist and reference exactly one shared slot owner",()=>{
  const load=name=>JSON.parse(readFileSync(new URL(name, import.meta.url)));
  const base=load("wrangler.jsonc"), backup=load("wrangler.recovery.jsonc");
  const by=(cfg,key)=>cfg.workflows.find(w=>w.binding===key);
  assert.deepEqual(base.triggers.crons.filter(s=>s===PRIMARY),[PRIMARY]);
  assert.deepEqual(backup.triggers.crons,[SECONDARY]);
  assert.deepEqual(by(backup,"TASK_SLOT"),{...by(base,"TASK_SLOT"),script_name:base.name});
  assert.notEqual(backup.name,base.name);
  assert.equal(backup.workers_dev,false);
});
test("duplicate task, competing destination, malformed zone, missing key all fail admission",()=>{
  for (const bad of [{id:task.id},{workflow:task.workflow,target:task.target},{calendar:"none"},
    {times:{UTC:["07:01"]}},{inputs:{}},{workflow:"../test.yml"},{target:"unregistered"}])
    assert.throws(()=>registry(JSON.stringify([task,{...other,...bad}])));
  assert.equal(plan({...task,enabled:false},stamp),null);
  assert.equal(plan(task,stamp+86400000),null);
});
test("missed primary, simultaneous tasks, repeated rescue and read-only audit",async()=>{
  const seen=new Map();
  const binding={
    create:async({id})=>{
      if(seen.has(id)) throw Error("exists");
      seen.set(id,{status:"complete",output:{id,run_id:10,run_attempt:1,job:task.job,job_id:25,conclusion:"success"}});
    },
    get:async(id)=>({status:async()=>id.startsWith("pulse-")?
      {status:"complete",output:{pulse:Number(id.slice(6)),hash:await fingerprint([task,other])}}:seen.get(id)})
  };
  assert.equal((await clock(binding,2)).length,2);
  await Promise.all([clock(binding,0),clock(binding,2)]);
  assert.equal(seen.size,2);
  assert.equal((await clock(binding,27))[0].result,"github_success");
  seen.delete(item.id);
  await assert.rejects(clock(binding,27));
  assert.equal(seen.size,1);
});
test("one failing task cannot block a sibling",async()=>{
  const started=[];
  await assert.rejects(clock({create:async({params})=>{
    if(params.task===task.id) throw Error("not available");
    if (params.task) started.push(params.task);
  }},0));
  assert.deepEqual(started,[other.id]);
});
test("lost response only reconciles through reads",async()=>{
  const calls=[];
  assert.equal((await send([get([]),get([]),new Error("timeout"),get([run]),run,jobs(job)],calls)).run_id,123);
  assert.deepEqual(calls,["GET","GET","POST","GET","GET","GET"]);
  const missing=[];
  await assert.rejects(send([get([]),get([]),new Error("lost"),get([])],missing));
  assert.deepEqual(missing,["GET","GET","POST","GET"]);
});
test("write step adopts a newly visible run and fails closed on a fresh read error",async()=>{
  const calls=[];
  assert.equal((await send([get([]),get([run]),run,jobs(job)],calls)).run_id,run.id);
  assert.deepEqual(calls,["GET","GET","GET","GET"]);
  const rejected=[];
  const failed=await send([get([]), 502],rejected);
  assert.equal(failed.dispatch,"not_sent");
  assert.equal(failed.phase,"last_lookup");
  assert.equal(failed.reason,"Run lookup failed: 502");
  assert.deepEqual(rejected,["GET","GET"]);
});
test("prior runs suppress POST, invalid state or identity never passes",async()=>{
  const calls=[];
  await send([get([run]),run,jobs(job)],calls);
  assert.deepEqual(calls,["GET","GET","GET"]);
  for(const bad of [{head_branch:"old"},{repository:{}},{display_title:"other"},{path:"other"},
      {event:"schedule"},{id:777},{conclusion:"failure"},{conclusion:"skipped"}])
    await assert.rejects(send([get([]),get([]),{workflow_run_id:123},{...run,...bad}]));
  for (const lookup of [get([run,run]),get([{...run,path:run.path+"@refs/pull/1/merge"}]),
    {...get([]),total_count:120},new Error("lookup unavailable")]) {
    const recorded=[];
    await assert.rejects(send([lookup],recorded));
    assert.deepEqual(recorded,["GET"]);
  }
});
test("exact run and job can sit on page two; incomplete pages fail before dispatch",async()=>{
  const otherRuns=Array.from({length:100},(_,index)=>({id:1000+index,display_title:"Another slot"}));
  const otherJobs=Array.from({length:100},(_,index)=>({id:2000+index,name:"Another job"}));
  const runPage={workflow_runs:otherRuns,total_count:101};
  const calls=[], paths=[];
  const result=await send([runPage,{workflow_runs:[run],total_count:101},run,
    {jobs:otherJobs,total_count:101},{jobs:[job],total_count:101}],calls,event,stamp,paths);
  assert.equal(result.run_id,123);
  assert.deepEqual(calls,["GET","GET","GET","GET","GET"]);
  assert.deepEqual(paths.map(url=>url.searchParams.get("page")),["1","2",null,"1","2"]);
  for (const invalid of [{workflow_runs:[run],total_count:102},{workflow_runs:[],total_count:101},
    {workflow_runs:[otherRuns[0]],total_count:101}]) {
    const methods=[];
    await assert.rejects(send([runPage,invalid],methods),/Run/);
    assert.deepEqual(methods,["GET","GET"]);
  }
  const capped=[];
  await assert.rejects(send([{...runPage,total_count:1000}],capped),/Incomplete Run lookup/);
  assert.deepEqual(capped,["GET"]);
  const duplicateTitle={...otherRuns[0],display_title:item.title};
  await assert.rejects(send([{...runPage,workflow_runs:[duplicateTitle,...otherRuns.slice(1)]},
    {workflow_runs:[run],total_count:101}]),/Duplicate slot/);
});
test("workflow success requires its own completed job on the exact attempt",async()=>{
  const paths=[];
  const completed={...run,run_attempt:2,path:run.path+"@refs/heads/main"};
  const required={...job,run_attempt:2};
  const output=await send([get([completed]),completed,jobs(required)],[],event,stamp,paths);
  assert.deepEqual(output,{id:item.id,run_id:123,run_attempt:2,job:"report",job_id:456,conclusion:"success"});
  assert.match(paths.at(-1).pathname,/\/runs\/123\/attempts\/2\/jobs$/);
  for (const invalid of [jobs(),jobs(job),jobs({...required,head_sha:"b".repeat(40)}),
    jobs({...required,id:0}), jobs({...required,run_id:456}), jobs({...required,conclusion:"skipped"}),jobs(required,required),
    {...jobs(required),total_count:101}]) {
    await assert.rejects(send([get([completed]),completed,invalid]),/job/i);
  }
});
test("explicit rejections preserve HTTP status and uncertain outcomes only use GET",async()=>{
  for (const status of [401,403,404,422]) {
    const calls=[];
    await assert.rejects(send([get([]),get([]),status],calls),new RegExp("HTTP "+status));
    assert.deepEqual(calls,["GET","GET","POST"]);
  }
  for (const status of [204,408,429,502]) {
    const calls=[];
    await send([get([]),get([]),status,get([run]),run,jobs(job)],calls);
    assert.deepEqual(calls,["GET","GET","POST","GET","GET","GET"]);
  }
});
test("bad or expired instance cannot submit",async()=>{
  const calls=[];
  await assert.rejects(send([],calls,{...event,instanceId:"forged"}));
  await assert.rejects(send([],calls,{...event,payload:{...event.payload,definition:"stale"}}),
    /Task definition changed/);
  assert.deepEqual(calls,[]);
  await assert.rejects(send([get([]),get([])],calls,event,stamp+9*60000),/expired task slot/);
  assert.deepEqual(calls,["GET","GET"]);
});
test("a silent primary, disabled workflow, or stale registry is visible even on idle days",async()=>{
  const stamp=Date.parse("2026-12-11T23:20:00Z");
  const check=b=>tick({...env,TASK_SLOT:b},{scheduledTime:stamp+120000,cron:SECONDARY},true,stamp+120000);
  const id="pulse-"+stamp;
  const signal={instanceId:id,payload:{pulse:stamp}};
  const calls=[];
  const request=async(url,opts)=>{
    assert.equal(opts.redirect,"manual");
    calls.push(opts.method||"GET");
    return {ok:true,json:async()=>({state:"active",path:".github/workflows/"+url.split("/").at(-1)})};
  };
  const output=await executeSlot(signal,{...env,ASHARE_GITHUB_TOKEN:"test"},step,request);
  assert.deepEqual(calls,["GET","GET"]);
  const binding={get:async()=>({status:async()=>({status:"complete",output})})};
  assert.equal((await check(binding)).find(row=>row.mode==="pulse").result,"healthy");
  await assert.rejects(check({get:async()=>{throw Error("missed")}}));
  output.hash="stale";
  await assert.rejects(check(binding));
  await assert.rejects(executeSlot(signal,{...env,ASHARE_GITHUB_TOKEN:"test"},step,
    async()=>({ok:true,json:async()=>({state:"disabled_manually"})})));
});
test("all previous daily routes run once, other cron expressions pass through unchanged",async(t)=>{
  t.mock.method(console,"log",()=>{});
  const seen=[];
  const initial=Date.parse("2026-12-12T00:00:00Z");
  const handle=routeClock({scheduled:c=>seen.push([c.cron,c.scheduledTime])});
  const pending=[];
  const context={waitUntil:p=>pending.push(p.catch(()=>{}))};
  // Simulate complete registry failure. Existing routes must still be invoked.
  for(let minute=0;minute<1440;minute+=5) {
    await handle({cron:PRIMARY,scheduledTime:initial+minute*60000+1500},{},context);
  }
  await handle({cron:"0 8,12 * * MON-FRI",scheduledTime:initial+8*3600000},{},context);
  const friday=initial-86400000+410*60000;
  await handle({cron:PRIMARY,scheduledTime:friday+1000},{},context);
  await Promise.all(pending);
  assert.deepEqual(seen,[["0 1 * * *",initial+3600000],["30 23 * * *",initial+1410*60000],
    ["0 8,12 * * MON-FRI",initial+8*3600000],[PRIMARY,friday]]);
});

test("two lists, same destination on disjoint times, exact minute and rescue with no duplicate dispatch",async()=>{
  const base={...task,calendar:"UTC",days:["Fri"],times:{UTC:["23:05"]},offset:1};
  const peer={...base,id:"second-slot",title:"other {slot}",times:{UTC:["23:15"]}};
  const split={...env,TASK_REGISTRY:JSON.stringify([peer]),TASK_REGISTRY_EXTRA:JSON.stringify([base])};
  assert.equal(registry(split.TASK_REGISTRY,split.TASK_REGISTRY_EXTRA).length,2);
  for (const wrong of [{offset:5},{grace:-1},{monthDays:[0]},{dates:["2026-02-29"]},{times:peer.times}])
    assert.throws(()=>registry(split.TASK_REGISTRY,JSON.stringify([{...base,...wrong}])));
  const event2={...event,payload:{...event.payload,definition:await definitionFingerprint(base)}};
  const actual=plan(base,stamp);
  assert.equal(Date.parse(actual.slot),stamp+60000);
  const prior={...run,created_at:actual.slot,display_title:actual.title};
  const rows=[get([prior]),prior,jobs(job)];
  const res=await executeSlot(event2,split,{...step,sleepUntil:async(_,until)=>assert.equal(+until,stamp+60000)},
    async(_,options)=>{assert.notEqual(options.method,"POST");return {ok:true,json:async()=>rows.shift()};},
    ()=>stamp+120000);
  assert.equal(res.run_id,prior.id);
  await assert.rejects(executeSlot(event2,split,{...step,sleepUntil:async()=>{}},
    async(_,options)=>{assert.notEqual(options.method,"POST");return {ok:true,json:async()=>get([])};},()=>stamp),/Early/);
});
