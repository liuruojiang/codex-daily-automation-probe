import {admit,targets,registry,fingerprint} from "./task-clock.mjs";

function github(env,def,request) {
  const [repo,key] = targets.get(def.target);
  if (!env[key]) throw Error("Missing target credential");
  const endpoint = "https://api.github.com/repos/"+repo+"/actions/";
  const api = "workflows/"+def.workflow;
  const call = (suffix, options={}) => request(endpoint+suffix, {
    headers: {Accept:"application/vnd.github+json","Content-Type":"application/json",
      Authorization:"Bearer "+env[key],"User-Agent":"registered-clock","X-GitHub-Api-Version":"2026-03-10"},
    signal:AbortSignal.timeout(15000),redirect:"manual",...options
  });
  const valid = (row,item) => row.event === "workflow_dispatch" && row.head_branch === "main" &&
    row.repository?.full_name === repo && row.path === ".github/workflows/"+def.workflow &&
    row.display_title === item.title && Number.isSafeInteger(row.id) && Date.parse(row.created_at)>=item.stamp;
  return {
    async lookup(item) {
      const q = new URLSearchParams({event:"workflow_dispatch",branch:"main",per_page:"100",created:">="+item.slot});
      const res = await call(api+"/runs?"+q);
      if (!res.ok) throw Error("Run lookup failed: "+res.status);
      const {workflow_runs:rows,total_count:count} = await res.json();
      if (!Array.isArray(rows) || rows.length!==count) throw Error("Incomplete lookup");
      const matches = rows.filter(row=>valid(row,item));
      if (matches.length>1) throw Error("Duplicate slot detected");
      return matches[0]?.id ?? null;
    },
    async post(item) {
      // An uncertain acceptance may only be followed by GETs.
      try {
        const res = await call(api+"/dispatches",{method:"POST",body:JSON.stringify({ref:"main",inputs:item.inputs})});
        if (res.status===200) {
          const body=await res.json();
          if (Number.isSafeInteger(body.workflow_run_id)) return body.workflow_run_id;
        }
      } catch {}
      return null;
    },
    async status(id,item) {
      const res=await call("runs/"+id);
      if (!res.ok) throw Error("Run read failed: "+res.status);
      const run=await res.json();
      if (!valid(run,item) || run.id!==id) throw Error("Run identity mismatch");
      return run.status==="completed" ? run.conclusion : null;
    }
  };
}

export async function executeSlot(event,env,step,request=fetch,now=Date.now) {
  const pulse=event.payload?.pulse;
  if (pulse!==undefined) {
    if (!Number.isSafeInteger(pulse) || pulse%3600000 || event.instanceId!=="pulse-"+pulse)
      throw Error("Invalid pulse");
    return step.do("Verify registered workflows",{retries:{limit:2,delay:"20 seconds"},timeout:"1 minute"},async()=>{
      const tasks=registry(env.TASK_REGISTRY);
      const enabled=tasks.filter(t=>t.enabled);
      await Promise.all(enabled.map(async t=>{
        const [repo,key]=targets.get(t.target);
        if (!env[key]) throw Error("Unbound target");
        const res=await request("https://api.github.com/repos/"+repo+"/actions/workflows/"+t.workflow,{
          headers:{Authorization:"Bearer "+env[key],"User-Agent":"registered-clock"},
          signal:AbortSignal.timeout(15000),redirect:"manual"});
        if(!res.ok) throw Error("Workflow lookup failed: "+t.id+" "+res.status);
        const row=await res.json();
        if(row.state!=="active" || row.path!==".github/workflows/"+t.workflow)
          throw Error("Unavailable workflow: "+t.id);
      }));
      return {pulse,hash:await fingerprint(tasks),count:enabled.length};
    });
  }
  const {def,item} = admit(event,env,new Date(event.timestamp).getTime());
  const client = github(env,def,request);
  const reads = {retries:{limit:2,delay:"5 seconds"},timeout:"25 seconds"};
  const prior = await step.do("Check original slot",reads,()=>client.lookup(item));
  let id = prior || await step.do("One dispatch",{retries:{limit:0,delay:"1 second"},timeout:"25 seconds"},()=>{
    admit(event,env,now());
    return client.post(item);
  });
  if (!id) id = await step.do("Reconcile uncertain dispatch",reads,async()=>{
    const found = await client.lookup(item);
    if (!found) throw Error("No matching run after dispatch");
    return found;
  });
  for (let i=0;i<22;i++) {
    const conclusion = await step.do("Check run "+i,reads,()=>client.status(id,item));
    if (conclusion) {
      if (conclusion!=="success") throw Error("Run "+id+" finished: "+conclusion);
      return {id:item.id,run_id:id,conclusion};
    }
    await step.sleep("Wait for run "+i,"1 minute");
  }
  throw Error("Run not confirmed in time: "+id);
}
