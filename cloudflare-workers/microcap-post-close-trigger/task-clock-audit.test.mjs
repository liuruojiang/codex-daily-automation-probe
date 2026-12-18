import assert from "node:assert/strict";
import {test} from "node:test";
import {definitionFingerprint, plan, registry, routeClock, SECONDARY, tick} from "./task-clock.mjs";

const minute = 60_000;
const slot = Date.parse("2026-11-01T05:30:00Z");
const task = {
  id:"clock-audit", target:"automation", workflow:"fixture.yml", job:"process",
  enabled:true, calendar:"America/New_York", days:["Sun"],
  title:"Test {slot}", times:{"America/New_York":["01:30"]},
  inputs:{date:"{date}",external_slot:"{slot}"}
};
const other = {...task,id:"clock-peer",workflow:"peer.yml"};
const recovery = (when) => ({cron:SECONDARY,scheduledTime:when});
const bindings = (tasks, slotBinding, auditBinding) => ({
  TASK_REGISTRY:JSON.stringify(tasks),
  TASK_SLOT:slotBinding,
  RECOVERY_CLOCK:auditBinding
});

test("registry rejects implicit task IDs, array-shaped inputs and absent job", () => {
  for (const bad of [
    {id:null}, {id:["clock-audit"]}, {id:undefined},
    {job:undefined}, {job:" "}, {inputs:["{slot}"]},
    {times:{"America/New_York":[["01:35"]]}}
  ]) {
    assert.throws(() => registry(JSON.stringify([{...task,...bad}])));
  }
});

test("local times choose the first occurrence when clocks move back an hour or half an hour", () => {
  assert.equal(plan(task,slot).stamp,slot);
  assert.equal(plan(task,slot+60*minute),null);
  const otherZone = {...task,calendar:"Australia/Lord_Howe",times:{"Australia/Lord_Howe":["01:45"]}};
  assert.ok(plan(otherZone,Date.parse("2026-04-04T14:45:00Z")));
  assert.equal(plan(otherZone,Date.parse("2026-04-04T15:15:00Z")),null);
  const sprung = {...task,times:{"America/New_York":["02:35"]}};
  assert.equal(plan(sprung,Date.parse("2026-03-08T06:35:00Z")),null);
  assert.equal(plan(sprung,Date.parse("2026-03-08T07:35:00Z")),null);
});

test("late rescue fills missed primary and +2 ticks without reserving a slot past its deadline", async () => {
  const seen = new Map();
  const binding = {
    async create({id,params}) {
      if (seen.has(id)) throw Error("exists");
      seen.set(id,params);
    },
    async get() { return {status:async()=>({status:"queued"})}; }
  };
  const schedule = recovery(slot+7*minute);
  const env = bindings([task],binding);
  assert.deepEqual(await tick(env,schedule,true,slot+9*minute),[]);
  assert.equal(seen.size,0);
  const results = await Promise.all([
    tick(env,schedule,true,schedule.scheduledTime),
    tick(env,schedule,true,schedule.scheduledTime)
  ]);
  assert.equal(seen.size,1);
  assert.ok(results.every(rows => rows[0].mode === "rescue-late"));
  const have = seen.get(plan(task,slot).id);
  assert.deepEqual(have,{task:task.id,stamp:slot,definition:await definitionFingerprint(task)});
  assert.equal(have.definition,await definitionFingerprint(Object.fromEntries(Object.entries(task).reverse())));
  assert.notEqual(have.definition,await definitionFingerprint({...task,job:"different"}));
});

test("failed audit retains a durable receipt with sibling results and reconciles lost create acknowledgement", async (t) => {
  const scheduled = slot + 27*minute;
  t.mock.method(Date,"now",()=>scheduled + 61_000);
  const taskSlot = {
    async get(id) {
      if (id === plan(task,slot).id) throw Error("missing instance");
      return {status:async()=>({
        status:"complete",output:{id,run_id:123,run_attempt:1,job:other.job,job_id:987,conclusion:"success"}
      })};
    }
  };
  const captured = [];
  const auditSlot = {
    async create(audit) {
      if (!captured.length) captured.push(audit);
      throw Error("lost acknowledgement");
    },
    async get(id) {
      assert.equal(id,"audit-"+scheduled);
      return {status:async()=>({status:"queued"})};
    }
  };
  const env = bindings([task,other],taskSlot,auditSlot);
  const promises = [];
  await routeClock(null,true)(recovery(Date.now()),env,{waitUntil:p=>promises.push(p)});
  await assert.rejects(promises[0],/missing instance/);
  assert.deepEqual(captured,[{
    id:"audit-"+scheduled,
    params:{
      stamp:scheduled,
      rows:[
        {id:plan(task,slot).id,mode:"audit",result:"failed",reason:"missing instance"},
        {id:plan(other,slot).id,mode:"audit",result:"github_success",run_id:123,run_attempt:1,job:other.job,job_id:987}
      ]
    }
  }]);
});

test("first audit distinguishes in-progress execution, and final audit checks an exact successful job",async()=>{
  const id = plan(task,slot).id;
  let state = {status:"running"};
  const env = bindings([task],{get:async()=>({status:async()=>state})});
  const at = lag => tick(env,recovery(slot+lag*minute),true,slot+lag*minute);
  assert.deepEqual(await at(27),[{id,mode:"audit",result:"pending",status:"running"}]);
  await assert.rejects(at(37),/needs review: running/);
  const output = {id,run_id:123,run_attempt:1,job:task.job,job_id:345,conclusion:"success"};
  state = {status:"complete",output:{...output,job:other.id}};
  await assert.rejects(at(27),/needs review: complete/);
  state.output = output;
  assert.equal((await at(37))[0].run_id,123);
});

test("late rescue allows only a final reader after a failed review",async()=>{
  const creates = [];
  const binding = {
    async create({id}) { creates.push(id); throw Error("already reserved"); },
    async get() { return {status:async()=>({status:"errored"})}; }
  };
  const stamp = slot+7*minute;
  await assert.rejects(tick(bindings([task],binding),recovery(stamp),true,stamp),/needs review: errored/);
  assert.deepEqual(creates,[plan(task,slot).id,"review-"+plan(task,slot).id,"recheck-"+plan(task,slot).id]);
});
