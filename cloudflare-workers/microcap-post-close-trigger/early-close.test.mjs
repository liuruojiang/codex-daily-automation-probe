import {test} from 'node:test';
import assert from 'node:assert/strict';
import {earlyClose} from './worker.js';
import {registry, plan, tick, PRIMARY, SECONDARY} from './task-clock.mjs';

test('old CN registry moves only the primary six-index tick',()=>{
  const row={id:'mom-cn-long',target:'allocation',enabled:true,workflow:'momentum-close-cn-long.yml',
    title:'close {slot}',job:'close',calendar:'Asia/Shanghai',days:['Tue'],
    times:{'Asia/Shanghai':['16:30','17:30']},inputs:{external_slot:'{slot}'}};
  const [def]=registry(JSON.stringify([row]));
  assert.ok(plan(def,Date.parse('2026-12-22T08:15Z')));
  assert.ok(!plan(def,Date.parse('2026-12-22T08:30Z')));
  assert.ok(plan(def,Date.parse('2026-12-22T09:30Z')));
});

test('precheck, retry, dated receipt and portfolio release',async t=>{
  const day='2026-12-22', posts=[], nav=[];
  let delivered=false, stamp;
  const env={GITHUB_TOKEN:'test', ASHARE_GITHUB_TOKEN:'test',SUBA_ENABLED:'true',
    ICIM_LEGULEGU_DAILY_ENABLED:'true',ICIM_FIX12_DURABLE_CLOSE_ENABLED:'true',
    PORTFOLIO_ENABLED:'true',ICIM_FIX12_NAV:{create:async e=>{nav.push(e.id);return {}}}};
  t.mock.method(Date,'now',()=>stamp);
  t.mock.method(globalThis,'fetch',async(url,init)=>{
    if(init.method==='POST'){posts.push([url,JSON.parse(init.body).inputs]);return new Response(null,{status:204})}
    if(url.includes('a-suba-close-'))return Response.json({total_count:0,artifacts:[]});
    const marker='ic-im-v1-4-r1-123456789012-close_confirmed-digest-delivered-'+day+'-abcdef123456';
    if(url.includes('/runs/33/artifacts'))return Response.json({artifacts:['ic-im-v1-4-r1-ledger',
      marker,marker+'-send-intent',marker+'-smtp-accepted'].map(name=>({name,expired:false,workflow_run:{id:33,head_sha:'abc'}}))});
    return Response.json({workflow_runs:delivered?[{id:33,head_branch:'main',head_sha:'abc',
      repository:{full_name:'liuruojiang/codex-daily-automation-probe'},created_at:day+'T10:01Z',
      path:'.github/workflows/ic-im-v1-4-daily-digest.yml',conclusion:'success',display_title:'icim-dispatch:icim-close-'+day}]:[]});
  });
  async function tick(utc){stamp=Date.parse(day+'T'+utc+'Z');await earlyClose(env,stamp)}
  await tick('08:45');assert.equal(posts.at(-1)[1].recover_current_session,day);
  await tick('09:00');assert.equal(nav.length,0);
  await tick('09:30');await tick('10:00');assert.equal(new Set(nav).size,1);
  assert.equal(posts.at(-1)[1].early_slot,day+'T10:00:00.000Z');
  delivered=true;await tick('10:30');assert.equal(posts.at(-1)[1].deliver_portfolio,true);
  assert.equal(posts.at(-1)[1].early_slot,day+'T10:30:00.000Z');
  assert.equal(nav.length,3);
  assert.equal(posts.length,5);
});

test('primary outage and duplicate ticks reserve a single dispatch without GitHub access',async()=>{
  const stamp=Date.parse('2026-12-22T08:45Z');
  const ids=new Set();
  const env={TASK_REGISTRY:JSON.stringify([{id:'other',target:'allocation',enabled:true,
    workflow:'other.yml',title:'other {slot}',job:'other',calendar:'Asia/Shanghai',
    times:{'Asia/Shanghai':['10:00']},days:['Tue'],inputs:{external_slot:'{slot}'}}]),
    TASK_SLOT:{create:async ({id})=>{if(ids.has(id)) throw Error('existing');ids.add(id);return {}},
      get:async id=>({status:async()=>({status:'complete',output:{id}})})}};
  for (const lag of [2,0,7]){
    const scheduledTime=stamp+lag*60000;
    const rows=await tick(env,{cron:lag?SECONDARY:PRIMARY,scheduledTime},lag!==0,scheduledTime,true);
    assert.equal(rows.find(r=>r.id==='cn-early-'+stamp).result,lag===2?'created':'complete');
  }
  assert.equal([...ids].filter(id=>id.startsWith('cn-early-')).length,1);
});

test('NAV restarts despite receipt recovery or lookup failure; unlinked recovery cannot release',async t=>{
  const day='2026-12-22', posts=[];
  let now=Date.parse(day+'T09:30Z'), count=0, linked=false, denied=false;
  const marker='ic-im-v1-4-r1-123456789012-close_confirmed-digest-delivered-'+day+'-abcdef123456';
  const env={GITHUB_TOKEN:'test',ASHARE_GITHUB_TOKEN:'test',PORTFOLIO_ENABLED:'true',
    ICIM_LEGULEGU_DAILY_ENABLED:'true',ICIM_FIX12_DURABLE_CLOSE_ENABLED:'true',
    ICIM_FIX12_NAV:{create:async()=>{if(++count===1)throw Error('network');return {}}}};
  t.mock.method(Date,'now',()=>now);
  t.mock.method(globalThis,'fetch',async(url,init)=>{
    if(init.method==='POST'){posts.push(JSON.parse(init.body).inputs);return new Response(null,{status:204})}
    if(denied)return new Response(null,{status:403});
    const runId=Number(url.match(/runs\/(\d+)\/artifacts/)?.[1]);
    if(runId){
      const names=runId===33?['ic-im-v1-4-r1-ledger',marker+'-send-intent',marker+'-smtp-accepted']:
        [marker,'icim-verified-receipt-33-'+(linked?'102':'103')];
      return Response.json({artifacts:names.map((name,i)=>({name,id:100+i,expired:false,workflow_run:{id:runId,head_sha:'abc'}}))});
    }
    return Response.json({workflow_runs:[33,34].map(id=>({id,head_branch:'main',head_sha:'abc',
      repository:{full_name:'liuruojiang/codex-daily-automation-probe'},created_at:day+'T09:33Z',
      path:'.github/workflows/ic-im-v1-4-daily-digest.yml',conclusion:id===33?'failure':'success',
      display_title:'icim-dispatch:icim-close-'+day}))});
  });
  await assert.rejects(earlyClose(env,now),/network/);
  now+=1800000;await earlyClose(env,now);
  assert.equal(posts.at(-1).deliver_portfolio,undefined);
  linked=true;now+=1800000;await earlyClose(env,now);
  assert.equal(posts.at(-1).deliver_portfolio,true);
  denied=true;now+=1800000;await assert.rejects(earlyClose(env,now),/403/);
  assert.equal(count,4);
  assert.equal(posts.length,3);
});
