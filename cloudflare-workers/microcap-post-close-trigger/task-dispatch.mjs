import {admit,definitionFingerprint,targets,registry,fingerprint} from "./task-clock.mjs";

const positiveId = value => Number.isSafeInteger(value) && value > 0;

function workflowPathMatches(path, workflow) {
  const expected = ".github/workflows/" + workflow;
  return path === expected || path === expected + "@refs/heads/main" || path === expected + "@main";
}

const encode = bytes => btoa(String.fromCharCode(...bytes)).replaceAll("+","-").replaceAll("/","_").replace(/=+$/,"");
const json64 = data => encode(new TextEncoder().encode(JSON.stringify(data)));

async function credentials(env,def,request) {
  const [repo,key] = targets.get(def.target);
  if (!env[key]) throw Error("Missing target credential");
  if (def.target !== "monthly") return [repo,env[key]];
  const app=JSON.parse(env[key]);
  if (!positiveId(app.installation) || !positiveId(app.id) ||
      !/^[a-z0-9-]+\/[a-z0-9-]+$/i.test(app.repo)) throw Error("Invalid application binding");
  const now=Math.floor(Date.now()/1000);
  const jwt=json64({alg:"RS256",typ:"JWT"})+"."+json64({iat:now-60,exp:now+300,iss:String(app.id)});
  const signer=await crypto.subtle.importKey("pkcs8",Uint8Array.from(atob(app.key),x=>x.charCodeAt(0)),
    {name:"RSASSA-PKCS1-v1_5",hash:"SHA-256"},false,["sign"]);
  const sig=await crypto.subtle.sign("RSASSA-PKCS1-v1_5",signer,new TextEncoder().encode(jwt));
  const res=await request("https://api.github.com/app/installations/"+app.installation+"/access_tokens",{
    method:"POST",redirect:"manual",signal:AbortSignal.timeout(15000),
    headers:{"User-Agent":"registered-clock",Accept:"application/vnd.github+json",
      "Content-Type":"application/json",Authorization:"Bearer "+jwt+"."+encode(new Uint8Array(sig))},
    body:JSON.stringify({repositories:[app.repo.split("/")[1]],permissions:{actions:"write"}})
  });
  if (!res.ok) throw Error("Cannot authenticate scoped application: "+res.status);
  const data=await res.json();
  if (data.repositories?.length!==1 || data.repositories[0].full_name!==app.repo ||
      data.permissions?.actions!=="write" || Object.keys(data.permissions).some(k=>!["actions","metadata"].includes(k)) ||
      typeof data.token!=="string" || !data.token) throw Error("Unexpected app scope");
  return [app.repo,data.token];
}

async function github(env,def,request) {
  const [repo,token] = await credentials(env,def,request);
  const endpoint = "https://api.github.com/repos/"+repo+"/actions/";
  const api = "workflows/"+def.workflow;
  const call = (suffix, options={}) => request(endpoint+suffix, {
    headers: {Accept:"application/vnd.github+json","Content-Type":"application/json",
      Authorization:"Bearer "+token,"User-Agent":"registered-clock","X-GitHub-Api-Version":"2026-03-10"},
    signal:AbortSignal.timeout(15000),redirect:"manual",...options
  });
  const valid = (row,item) => row.event === "workflow_dispatch" && row.head_branch === "main" &&
    row.repository?.full_name === repo && workflowPathMatches(row.path,def.workflow) &&
    row.display_title === item.title && positiveId(row.id) && Date.parse(row.created_at)>=item.stamp;
  async function readCollection(path, params, field, label) {
    const perPage = 100;
    const rows = [];
    const ids = new Set();
    let total;
    for (let page=1; total===undefined || rows.length<total; page++) {
      const query = new URLSearchParams({...params,per_page:String(perPage),page:String(page)});
      const response = await call(path+"?"+query);
      if (!response.ok) throw Error(label+" lookup failed: "+response.status);
      const body = await response.json();
      const count = body.total_count;
      const chunk = body[field];
      // GitHub caps filtered workflows at 1,000 results. A capped list cannot prove absence.
      if (!Number.isSafeInteger(count) || count<0 || count>=1000 ||
          (total!==undefined && count!==total) || !Array.isArray(chunk) ||
          chunk.length!==Math.min(perPage,count-rows.length)) throw Error("Incomplete "+label+" lookup");
      total = count;
      for (const row of chunk) {
        if (!positiveId(row?.id) || ids.has(row.id)) throw Error("Invalid or repeated "+label+" result");
        ids.add(row.id);
        rows.push(row);
      }
    }
    return rows;
  }
  return {
    async lookup(item) {
      const rows = await readCollection(api+"/runs",
        {event:"workflow_dispatch",branch:"main",created:">="+item.slot},"workflow_runs","Run");
      const matches = rows.filter(row=>row.display_title===item.title);
      if (matches.length>1) throw Error("Duplicate slot detected");
      if (matches.length && !valid(matches[0],item)) throw Error("Prior run identity mismatch");
      return matches[0]?.id ?? null;
    },
    async post(item) {
      // An uncertain acceptance may only be followed by GETs.
      let res;
      try {
        res = await call(api+"/dispatches",{method:"POST",body:JSON.stringify({ref:"main",inputs:item.inputs})});
      } catch {
        return null;
      }
      if (res.status>=400 && res.status<500 && ![408,409,425,429].includes(res.status))
        throw Error("Dispatch rejected: HTTP " + res.status);
      if (res.status!==200) return null;
      try {
        const body=await res.json();
        if (positiveId(body.workflow_run_id)) return body.workflow_run_id;
      } catch {}
      return null;
    },
    async status(id,item) {
      const res=await call("runs/"+id);
      if (!res.ok) throw Error("Run read failed: "+res.status);
      const run=await res.json();
      if (!valid(run,item) || run.id!==id) throw Error("Run identity mismatch");
      if (run.status!=="completed") return null;
      if (typeof run.conclusion!=="string" || !run.conclusion) throw Error("Missing terminal run conclusion: "+id);
      if (!positiveId(run.run_attempt) || !/^[a-f0-9]{40}$/.test(run.head_sha))
        throw Error("Incomplete terminal run identity: "+id);
      return {conclusion:run.conclusion,attempt:run.run_attempt,headSha:run.head_sha};
    },
    async verifyJob(id,run) {
      const jobs=await readCollection("runs/"+id+"/attempts/"+run.attempt+"/jobs",{},"jobs","Job");
      const matches=jobs.filter(job=>job.name===def.job);
      if (matches.length!==1) throw Error("Missing or ambiguous required job "+def.job+": "+id);
      const [job]=matches;
      if (!positiveId(job.id) || job.run_id!==id || job.run_attempt!==run.attempt || job.head_sha!==run.headSha)
        throw Error("Required job identity mismatch: "+id);
      if (job.status!=="completed" || job.conclusion!=="success")
        throw Error("Required job "+def.job+" finished: "+(job.conclusion || job.status));
      return job.id;
    }
  };
}

export async function executeSlot(event,env,step,request=fetch,now=Date.now) {
  const pulse=event.payload?.pulse;
  if (pulse!==undefined) {
    if (!Number.isSafeInteger(pulse) || pulse%600000 || event.instanceId!=="pulse-"+pulse)
      throw Error("Invalid pulse");
    return step.do("Verify registered workflows",{retries:{limit:2,delay:"20 seconds"},timeout:"1 minute"},async()=>{
      const tasks=registry(env.TASK_REGISTRY,env.TASK_REGISTRY_EXTRA);
      const enabled=tasks.filter(t=>t.enabled);
      await Promise.all(enabled.map(async t=>{
        const [repo,token]=await credentials(env,t,request);
        const res=await request("https://api.github.com/repos/"+repo+"/actions/workflows/"+t.workflow,{
          headers:{Accept:"application/vnd.github+json",Authorization:"Bearer "+token,
            "User-Agent":"registered-clock","X-GitHub-Api-Version":"2026-03-10"},
          signal:AbortSignal.timeout(15000),redirect:"manual"});
        if(!res.ok) throw Error("Workflow lookup failed: "+t.id+" "+res.status);
        const row=await res.json();
        if(row.state!=="active" || !workflowPathMatches(row.path,t.workflow))
          throw Error("Unavailable workflow: "+t.id);
      }));
      return {pulse,hash:await fingerprint(tasks),count:enabled.length};
    });
  }
  const {def,item} = admit(event,env,new Date(event.timestamp).getTime());
  if (event.payload.definition!==await definitionFingerprint(def)) throw Error("Task definition changed before dispatch");
  const due=Date.parse(item.slot)+(def.grace || 0)*60000;
  if (due>item.stamp) await step.sleepUntil("Wait for exact business minute",new Date(due));
  const client = await github(env,def,request);
  const reads = {retries:{limit:2,delay:"5 seconds"},timeout:"25 seconds"};
  const prior = await step.do("Check original slot",reads,()=>client.lookup(item));
  let id = prior || await step.do("One dispatch",{retries:{limit:0,delay:"1 second"},timeout:"45 seconds"},async()=>{
    // A runtime restart can re-enter this step after the first lookup was saved.
    const current = await client.lookup(item);
    if (current) return current;
    const currentTime=now();
    admit(event,env,currentTime);
    if (currentTime<due) throw Error("Early clock dispatch");
    return client.post(item);
  });
  if (!id) id = await step.do("Reconcile uncertain dispatch",reads,async()=>{
    const found = await client.lookup(item);
    if (!found) throw Error("No matching run after dispatch");
    return found;
  });
  for (let i=0;i<32;i++) {
    const run = await step.do("Check run "+i,reads,()=>client.status(id,item));
    if (run) {
      if (run.conclusion!=="success") throw Error("Run "+id+" finished: "+run.conclusion);
      const jobId = await step.do("Verify required job",reads,()=>client.verifyJob(id,run));
      return {id:item.id,run_id:id,run_attempt:run.attempt,job:def.job,job_id:jobId,conclusion:run.conclusion};
    }
    await step.sleep("Wait for run "+i,"1 minute");
  }
  throw Error("Run not confirmed in time: "+id);
}
