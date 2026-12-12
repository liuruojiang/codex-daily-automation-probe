import assert from "node:assert/strict";
import {test} from "node:test";
import {readFileSync} from "node:fs";
import {PRIMARY,SECONDARY,routeClock,fingerprint,registry,plan,tick,targets} from "./task-clock.mjs";
import {executeSlot} from "./task-dispatch.mjs";

const stamp = Date.parse("2026-12-11T23:05:00Z");
const task = {id:"clock-one",enabled:true,target:"automation",workflow:"local-example.yml",
  title:"Example {slot}",calendar:"America/New_York",days:["Fri"],
  times:{"Asia/Shanghai":["07:05"]},inputs:{date:"{date}",external_slot:"{slot}"}};
const other = {...task,id:"clock-two",workflow:"independent.yml",target:"allocation"};
const item = plan(task,stamp);
const event = {instanceId:item.id,payload:{task:task.id,stamp},timestamp:new Date(stamp)};
const env = {TASK_REGISTRY:JSON.stringify([task,other]),GITHUB_TOKEN:"test-only"};
const run = {id:123,event:"workflow_dispatch",head_branch:"main",display_title:item.title,
  path:".github/workflows/"+task.workflow,created_at:item.slot,status:"completed",conclusion:"success",
  repository:{full_name:targets.get(task.target)[0]}};
const step = {do:(_,opts,fn)=>fn(), sleep:async()=>{}};
const get = rows => ({workflow_runs:rows,total_count:rows.length});
const send = (queue,methods=[],e=event,time=stamp)=>executeSlot(e,env,step,async(url,opts)=>{
  assert.equal(opts.redirect,"manual");
  methods.push(opts.method||"GET");
  const row=queue.shift();
  if (row instanceof Error) throw row;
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
      seen.set(id,{status:"complete",output:{id,run_id:10,conclusion:"success"}});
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
  assert.equal((await send([get([]),new Error("timeout"),get([run]),run],calls)).run_id,123);
  assert.deepEqual(calls,["GET","POST","GET","GET"]);
  const missing=[];
  await assert.rejects(send([get([]),new Error("lost"),get([])],missing));
  assert.deepEqual(missing,["GET","POST","GET"]);
});
test("prior runs suppress POST, invalid state or identity never passes",async()=>{
  const calls=[];
  await send([get([run]),run],calls);
  assert.deepEqual(calls,["GET","GET"]);
  for(const bad of [{head_branch:"old"},{repository:{}},{display_title:"other"},{path:"other"},
      {event:"schedule"},{id:777},{conclusion:"failure"},{conclusion:"skipped"}])
    await assert.rejects(send([get([]),{workflow_run_id:123},{...run,...bad}]));
  for (const lookup of [get([run,run]),{...get([]),total_count:120},new Error("lookup unavailable")]) {
    const recorded=[];
    await assert.rejects(send([lookup],recorded));
    assert.deepEqual(recorded,["GET"]);
  }
});
test("bad or expired instance cannot submit",async()=>{
  const calls=[];
  await assert.rejects(send([],calls,{...event,instanceId:"forged"}));
  await assert.rejects(send([get([])],calls,event,stamp+9*60000));
  assert.deepEqual(calls,["GET"]);
});
test("a silent primary, disabled workflow, or stale registry is visible even on idle days",async()=>{
  const stamp=Date.parse("2026-12-11T23:10:00Z");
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
  assert.equal((await check(binding))[0].result,"healthy");
  await assert.rejects(check({get:async()=>{throw Error("missed")}}));
  output.hash="stale";
  await assert.rejects(check(binding));
  await assert.rejects(executeSlot(signal,{...env,ASHARE_GITHUB_TOKEN:"test"},step,
    async()=>({ok:true,json:async()=>({state:"disabled_manually"})})));
});
test("all previous daily routes run once, other cron expressions pass through unchanged",async()=>{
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
  await Promise.all(pending);
  assert.deepEqual(seen,[["0 1 * * *",initial+3600000],["30 23 * * *",initial+1410*60000],
    ["0 8,12 * * MON-FRI",initial+8*3600000]]);
});
