import {test} from "node:test";
import assert from "node:assert/strict";
import {recoverCloses, withCloseScan} from "./close-recovery.mjs";

test("original primary remains independent; only one reservation on the 15-minute tick",async()=>{
  const tasks=[],runs=[],pending=[];
  const env={TASK_REGISTRY:"[]",TASK_SLOT:{async create(item){tasks.push(item);return {};}}};
  const route=withCloseScan(c=>runs.push(c));
  for(const [cron,t] of [["*/5 * * * *",NOW+1],["*/5 * * * *",NOW+5*M],["other",NOW]])
    route({cron,scheduledTime:t},env,{waitUntil(p){pending.push(p);}});
  await Promise.all(pending);
  assert.equal(runs.length,3);
  assert.deepEqual(tasks,[{id:"close-scan-"+NOW,params:{closeScan:NOW}}]);
});

const BASE="https://api.github.com/repos/liuruojiang/multi-asset-allocation/actions/";
const OWNER="liuruojiang", SHA="a".repeat(40), ID=1475146168;
const ENV={ASHARE_GITHUB_TOKEN:"offline-fixture-never-log"};
const NOW=Date.parse("2027-01-01T06:20:00Z"), M=60_000;
const KEYS=["usma","abc","us-long","cn-long","subd-cn"];
const route=k=>k==="usma"?"usma-close-daily-mail.yml":"momentum-close-"+k+".yml";
const day="2026-12-31";
const iso=t=>new Date(t).toISOString().replace(".000Z","Z");

function fixture(stamp=NOW) {
  let seq=0;
  const artifacts=new Map(), runs=new Map(), calls=[], posts=[];
  function run(key,opts={}) {
    const repo={id:ID,full_name:OWNER+"/multi-asset-allocation",private:true};
    const row={id:++seq,head_branch:"main",head_sha:SHA,actor:{login:OWNER},triggering_actor:{login:OWNER},
      path:".github/workflows/"+route(key),event:"workflow_dispatch",display_title:"normal close",
      repository:repo,head_repository:{...repo},status:"completed",conclusion:"failure",
      created_at:iso(stamp-100*M),...opts};
    if(!runs.has(route(key)))runs.set(route(key),[]);
    runs.get(route(key)).push(row);
    return row;
  }
  function marker(key,date=day,kind="due",source=run(key)) {
    const name="close-"+kind+"-v1-"+key+"-"+date;
    const item={name,id:++seq,expired:false,expires_at:iso(stamp+90*86400000),size_in_bytes:300,
      digest:"sha256:"+"1".repeat(64), workflow_run:{head_branch:"main",head_sha:source.head_sha,
        id:source.id,repository_id:ID,head_repository_id:ID}};
    if(!artifacts.has(name))artifacts.set(name,[]);
    artifacts.get(name).push(item);
    return item;
  }
  function retry(key,date,minutes,extra={}) {
    const slot=iso(stamp-minutes*M);
    return run(key,{display_title:`Close recovery ${key} ${date} · ${slot}`,created_at:slot,...extra});
  }
  async function request(url,opts) {
    calls.push([url,opts]);
    const path=new URL(url).pathname, query=new URL(url).searchParams;
    if(opts.method==="POST") {
      posts.push([path.split("/").at(-2),JSON.parse(opts.body)]);
      return Response.json({workflow_run_id:++seq});
    }
    const lookup=path.endsWith("/artifacts");
    const rows=(lookup?artifacts.get(query.get("name")):runs.get(path.split("/").at(-2)))??[];
    const start=(Number(query.get("page"))-1)*100;
    return Response.json({total_count:rows.length,[lookup?"artifacts":"workflow_runs"]:rows.slice(start,start+100)});
  }
  async function scan(send=request,env=ENV) {
    const stats=await recoverCloses(env,stamp,send,stamp+600);
    assert.doesNotMatch(JSON.stringify(stats),/offline-fixture|github|Authorization|liuruojiang/);
    assert.ok(stats.calls<=40);
    assert.ok(calls.every(([url,opts])=>url.startsWith(BASE) && opts.redirect==="manual" &&
      opts.headers.Authorization==="Bearer "+ENV.ASHARE_GITHUB_TOKEN));
    return stats;
  }
  return {stamp, marker,run,retry,scan,request,calls,posts};
}

test("empty scan: five local calendars, three dates each, no paid or run lookups",async()=>{
  const x=fixture(Date.parse("2026-12-31T23:05:00Z"));
  const stats=await x.scan();
  assert.equal(stats.status,"idle");
  assert.equal(stats.calls,15);
  assert.equal(stats.checked,15);
  const names=x.calls.map(([url])=>new URL(url).searchParams.get("name"));
  assert.ok(names.every(n=>n.startsWith("close-due-v1-")));
  for(const key of KEYS){
    const today=key.endsWith("-cn")||key==="cn-long"?"2027-01-01":"2026-12-31";
    assert.ok(names.includes("close-due-v1-"+key+"-"+today));
  }
  const older=new Set();
  for(let t=0;t<6;t++) {
    const y=fixture(NOW+t*15*M);
    await y.scan();
    for(const [url] of y.calls) {
      const name=new URL(url).searchParams.get("name");
      if(name.startsWith("close-due-v1-us-long-")) older.add(name.slice(-10));
    }
  }
  assert.deepEqual([...older].sort(),["2026-12-25","2026-12-26","2026-12-27","2026-12-28","2026-12-29","2026-12-30","2026-12-31","2027-01-01"]);
});

test("February 4 close stays discoverable before China reopens February 15 without extra reads",async()=>{
  const keys=["cn-long","subd-cn"], date="2027-02-04";
  const found=[];
  for (let i=0;i<13;i++) {
    const x=fixture(Date.parse("2027-02-14T21:05:00Z")+i*15*M);
    for (const k of keys)
      x.marker(k,date,"due",x.run(k,{created_at:"2027-02-04T09:20:00Z"}));
    assert.equal((await x.scan()).checked,15);
    for (const [path,body] of x.posts) {
      assert.equal(body.inputs.date,date);
      found.push(path);
    }
  }
  assert.deepEqual(found.sort(),keys.map(route).sort());
});

test("multiple paid observations in matching runs, one run lookup per workflow",async()=>{
  const x=fixture();
  for (const k of KEYS) for(const d of [day,"2027-01-01"]) {
    x.marker(k,d); x.marker(k,d,"paid"); x.marker(k,d,"paid");
  }
  const stats=await x.scan();
  assert.equal(stats.paid,10);
  assert.equal(stats.calls,30);
  assert.equal(stats.status,"idle");
  assert.equal(x.posts.length,0);
});

test("all workflows use original date, earliest due run and exact UTC slot",async()=>{
  const x=fixture(), expected=[];
  for (const k of KEYS) {
    x.marker(k,day,"due",x.run(k,{created_at:iso(NOW-80*M)}));
    const due=x.marker(k);
    expected.push([route(k),{ref:"main",inputs:{date:day,deliver:true,external_slot:iso(NOW),
      recovery_run:String(due.workflow_run.id)}}]);
  }
  const stats=await x.scan();
  assert.equal(stats.dispatched,5);
  assert.deepEqual(x.posts.sort(),expected.sort());
});

test("untrusted markers never authorize recovery or mark a valid debt paid",async()=>{
  for (const tamper of [
    (a)=>a.expired=true,(a)=>a.expires_at=iso(NOW-M),(a)=>a.workflow_run.head_repository_id=42,
    (a)=>a.workflow_run.repository_id=42,(a)=>a.workflow_run.head_branch="test",
    (a)=>a.workflow_run.head_sha="b".repeat(40),(a)=>a.digest="bad",
    (_,r)=>r.actor.login="other",(_,r)=>r.triggering_actor.login="other",
    (_,r)=>r.path=".github/workflows/momentum-close-subd-cn.yml",
    (_,r)=>r.event="pull_request",(_,r)=>r.head_branch="test",(_,r)=>r.repository.private=false,
    (_,r)=>r.inputs={date:"2026-12-29"},(_,r)=>r.display_title="Close recovery abc 2026-12-29 · 2026-12-31T02:20:00Z"
  ]) {
    for(const type of ["due","paid"]) {
      const x=fixture(),r=x.run("abc");
      if(type==="paid") x.marker("abc");
      const a=x.marker("abc",day,type,r); tamper(a,r);
      const s=await x.scan();
      assert.equal(s.paid,0);
      assert.equal(x.posts.length,type==="paid"?1:0,String(tamper));
    }
  }
});

test("active, queued and recent attempts block; old attempts become daily",async()=>{
  for (const status of ["in_progress","queued","waiting","pending","requested"]) {
    const x=fixture(); x.marker("abc"); x.run("abc",{status}); await x.scan(); assert.equal(x.posts.length,0);
  }
  for (const [key,minutes,n] of [["us-long",29,0],["us-long",30,1],["abc",64,0],["abc",65,1],
                                ["cn-long",200,0],["cn-long",1441,1]]) {
    const x=fixture(key==="cn-long"?NOW+120*M:NOW);
    x.marker(key,day,"due",x.run(key,{created_at:iso(x.stamp-1500*M)}));
    x.retry(key,day,minutes); await x.scan(); assert.equal(x.posts.length,n,key+minutes);
  }
});

test("later successful trusted fix or exact preview can shorten daily backoff",async()=>{
  for(const [fields,n] of [
    [{inputs:{date:day}},1],[{inputs:{date:"2026-12-30"}},0],[{head_sha:"b".repeat(40)},1],
    [{head_sha:"b".repeat(40),triggering_actor:{login:"bot"}},0],[{conclusion:"failure",inputs:{date:day}},0]
  ]) {
    const x=fixture(NOW+120*M); x.marker("cn-long");x.retry("cn-long",day,90);
    x.run("cn-long",{display_title:"Momentum close cn-long · preview",created_at:iso(x.stamp-5*M),
      conclusion:"success",...fields});
    await x.scan(); assert.equal(x.posts.length,n);
  }
});

test("USMA waits through New York scheduled hours in both seasons",async()=>{
  for(const [stamp,date,n] of [["2027-01-01T02:20:00Z",day,0],["2027-01-01T02:35:00Z",day,1],
       ["2026-07-16T01:20:00Z","2026-07-15",0],["2026-07-16T01:35:00Z","2026-07-15",1]]) {
    const x=fixture(Date.parse(stamp));x.marker("usma",date);await x.scan();assert.equal(x.posts.length,n);
  }
});

test("near ordinary close slots let the main clock handle delivery",async()=>{
  const x=fixture(Date.parse("2026-12-31T23:05:00Z"));x.marker("abc");
  const task={id:"mom-abc",enabled:true,workflow:route("abc"),target:"allocation",job:"close / report",
    title:"Momentum close abc · {slot}",calendar:"Etc/GMT+12",days:["Thu"],
    times:{"Asia/Shanghai":["07:20"]},inputs:{date:"{date}",external_slot:"{slot}",deliver:true}};
  const s=await x.scan(x.request,{...ENV,TASK_REGISTRY:JSON.stringify([task])});
  assert.equal(s.deferred,1);assert.equal(x.posts.length,0);
});

test("API failure and uncertain POST remain isolated and never retried",async()=>{
  const x=fixture();x.marker("abc");x.marker("us-long");
  let writes=0;
  const s=await x.scan((url,opts)=>{
    if(url.includes("cn-long")) throw Error(ENV.ASHARE_GITHUB_TOKEN);
    if(url.includes("abc.yml/runs"))return Response.json({total_count:2,workflow_runs:[]});
    if(opts.method==="POST"){writes++;throw Error("timeout "+ENV.ASHARE_GITHUB_TOKEN);}
    return x.request(url,opts);
  });
  assert.equal(s.status,"partial");assert.equal(writes,1);assert.equal(s.unknown,1);assert.ok(s.errors>=2);
});

test("budget is hard even under paginated floods and incomplete scans",async()=>{
  const x=fixture();
  for(const key of KEYS){
    x.marker(key);
    for(let i=0;i<820;i++) x.run(key,{status:"in_progress"});
  }
  const s=await x.scan();
  assert.equal(s.calls,40);assert.equal(x.calls.length,40);assert.equal(x.posts.length,0);
  assert.ok(s.limited>0);
});

test("stale, off-grid and unauthenticated scans are no-ops",async()=>{
  for(const [env,t,now] of [[{},NOW,NOW],[ENV,NOW+M,NOW+M],[ENV,NOW,NOW+5*M],[ENV,NOW,NOW-1]]) {
    const s=await recoverCloses(env,t,()=>{throw Error("unexpected");},now);
    assert.equal(s.calls,0);
  }
});

test("live through the following session and UTC BTC day; weekends and stale receipts get probes",async()=>{
  for (const [key,slot,date,lag,writes] of [
    ["abc","2026-12-31T19:20:00Z","2026-12-30",95,1],
    ["cn-long","2026-12-31T06:50:00Z","2026-12-30",90,1],
    ["subd-cn","2026-12-31T07:35:00Z","2026-12-30",90,0],
    ["us-long","2026-12-31T23:50:00Z","2026-12-30",90,1],
    ["usma","2026-12-31T22:20:00Z","2026-12-30",90,0],
    ["abc","2026-12-31T23:35:00Z","2026-12-30",1500,1],
    ["usma","2027-01-02T22:20:00Z","2027-01-01",130,1]
  ]) {
    const x=fixture(Date.parse(slot));
    x.marker(key,date,"due",x.run(key,{created_at:iso(x.stamp-1800*M)}));
    x.retry(key,date,lag); await x.scan(); assert.equal(x.posts.length,writes,key+slot);
  }
});

test("a successful preview without inputs needs a same-day, same-run artifact",async()=>{
  for (const k of ["abc","usma"]) for(const match of [true,false]){
    const x=fixture(Date.parse("2026-12-31T23:20:00Z"));
    const date="2026-12-30";
    x.marker(k,date,"due",x.run(k,{created_at:iso(x.stamp-1450*M)}));
    x.retry(k,date,120);
    const run=x.run(k,{display_title:"verified preview",inputs:null,created_at:iso(x.stamp-50*M),
      run_attempt:1,conclusion:"success"});
    const artifact=x.marker(k,"unused","preview",run);
    const d=match?date:day;
    artifact.name=k==="abc"?"abc-tiingo-"+d+"-false-"+SHA:"usma-daily-report-"+d+"-1";
    await x.scan((url,opts)=>url.includes("/runs/"+run.id+"/artifacts")?
      Response.json({total_count:1,artifacts:[artifact]}):x.request(url,opts));
    assert.equal(x.posts.length,match?1:0,k);
  }
});
