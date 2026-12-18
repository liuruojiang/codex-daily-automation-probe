import {admit,definitionFingerprint,targets,registry,fingerprint,reserve,slotState,unsent} from "./task-clock.mjs";
import {TemporaryRead,readResponse,checkHttp,checkTargets} from "./clock-requests.mjs";

const positiveId = value => Number.isSafeInteger(value) && value > 0;

function workflowPathMatches(path, workflow) {
  const expected = ".github/workflows/" + workflow;
  return path === expected || path === expected + "@refs/heads/main" || path === expected + "@main";
}

const encode = bytes => btoa(String.fromCharCode(...bytes)).replaceAll("+","-").replaceAll("/","_").replace(/=+$/,"");
const json64 = data => encode(new TextEncoder().encode(JSON.stringify(data)));

async function credentials(env,def,request,charge=()=>{}) {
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
  charge();
  const res=await readResponse(request,"https://api.github.com/app/installations/"+app.installation+"/access_tokens",{
    method:"POST",
    headers:{"User-Agent":"registered-clock",Accept:"application/vnd.github+json",
      "Content-Type":"application/json",Authorization:"Bearer "+jwt+"."+encode(new Uint8Array(sig))},
    body:JSON.stringify({repositories:[app.repo.split("/")[1]],permissions:{actions:"write"}})
  });
  checkHttp(res,"Cannot authenticate scoped application");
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
  const call = (suffix, options={}) => readResponse(request,endpoint+suffix, {
    headers: {Accept:"application/vnd.github+json","Content-Type":"application/json",
      Authorization:"Bearer "+token,"User-Agent":"registered-clock","X-GitHub-Api-Version":"2026-03-10"},
    ...options
  });
  function microcapOrigin(row,item) {
    if (!["microcap-open-notice","microcap-open-retry"].includes(def.id)) return true;
    const owner = repo.split("/")[0];
    return row.head_repository?.full_name===repo && row.actor?.login===owner &&
      row.triggering_actor?.login===owner && Date.parse(row.created_at)<Date.parse(item.date+"T16:00:00Z") &&
      (row.inputs==null || Object.entries(item.inputs).every(([k,v])=>row.inputs[k]===v));
  }
  const valid = (row,item) => row.event === "workflow_dispatch" && row.head_branch === "main" &&
    row.repository?.full_name === repo && workflowPathMatches(row.path,def.workflow) &&
    row.display_title === item.title && positiveId(row.id) && Date.parse(row.created_at)>=Date.parse(item.slot) &&
    microcapOrigin(row,item);
  async function readCollection(path, params, field, label) {
    const perPage = 100;
    const rows = [];
    const ids = new Set();
    let total;
    for (let page=1; total===undefined || rows.length<total; page++) {
      const query = new URLSearchParams({...params,per_page:String(perPage),page:String(page)});
      const response = await call(path+"?"+query);
      checkHttp(response,label+" lookup failed");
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
    async verifyJob(id,run,item) {
      const jobs=await readCollection("runs/"+id+"/attempts/"+run.attempt+"/jobs",{},"jobs","Job");
      const matches=jobs.filter(job=>job.name===def.job);
      if (matches.length!==1) throw Error("Missing or ambiguous required job "+def.job+": "+id);
      const [job]=matches;
      if (!positiveId(job.id) || job.run_id!==id || job.run_attempt!==run.attempt || job.head_sha!==run.headSha)
        throw Error("Required job identity mismatch: "+id);
      if (job.status!=="completed" || job.conclusion!=="success")
        throw Error("Required job "+def.job+" finished: "+(job.conclusion || job.status));
      if (def.id!=="microcap-open-notice") return {job_id:job.id};
      // The notice job is the sole SMTP owner. A watch exists even when no email was due.
      const artifacts=await readCollection("runs/"+id+"/artifacts",{},"artifacts","Notice artifact");
      const valid=artifacts.filter(a=>a.expired===false && a.workflow_run?.id===id &&
        a.workflow_run?.head_sha===run.headSha && positiveId(a.size_in_bytes));
      const watch=valid.filter(a=>a.name==="micro-open-watch-"+id+"-"+run.attempt);
      if (watch.length!==1) throw Error("Missing or ambiguous notice watch: "+id);
      const checkStep = name => {
        const matching=job.steps?.filter(s=>s.name===name && s.status==="completed");
        if (matching?.length!==1) throw Error("Missing notice step: "+name);
        return matching[0].conclusion;
      };
      const sent=checkStep("Notify the existing A-share mailbox");
      const verified=checkStep("Verify exact Gmail receipt");
      const saved=checkStep("Preserve SMTP acceptance");
      let delivery;
      if (sent==="success") {
        const prefix="micro-open-notice-"+item.date+"-";
        // BaoStock's independently scoped conflict message can accompany the main notice.
        const intents=valid.filter(a=>a.name.startsWith(prefix) && a.name.endsWith("-intent") &&
          !a.name.startsWith(prefix+"bao-conflict-"));
        if (intents.length!==1 || verified!=="success" || !["success","skipped"].includes(saved))
          throw Error("Incomplete notice receipt: "+id);
        const receipts=valid.filter(a=>a.name===intents[0].name.slice(0,-7)+"-smtp");
        if (receipts.length!==(saved==="success" ? 1 : 0)) throw Error("Incomplete notice receipt: "+id);
        // The send step can find an existing Gmail message and return without SMTP.
        delivery=saved==="success" ? "smtp_and_inbox_checked" : "existing_inbox_checked";
      } else {
        if (sent!=="skipped" || saved!=="skipped" || !["skipped","success"].includes(verified))
          throw Error("Unverified notice outcome: "+id);
        delivery=verified==="success" ? "prior_inbox_checked" : "watch_only";
      }
      return {job_id:job.id,watch_id:watch[0].id,delivery};
    }
  };
}

export async function executeSlot(event,env,step,request=fetch,now=Date.now) {
  const pulse=event.payload?.pulse;
  if (pulse!==undefined) {
    if (!Number.isSafeInteger(pulse) || pulse%600000 || event.instanceId!=="pulse-"+pulse)
      throw Error("Invalid pulse");
    const tasks=registry(env.TASK_REGISTRY,env.TASK_REGISTRY_EXTRA);
    const summary=await checkTargets(tasks,step,
      (def,charge)=>credentials(env,def,request,charge),
      async(t,repo,token)=>{
        const res=await readResponse(request,"https://api.github.com/repos/"+repo+"/actions/workflows/"+t.workflow,{
          headers:{Accept:"application/vnd.github+json",Authorization:"Bearer "+token,
            "User-Agent":"registered-clock","X-GitHub-Api-Version":"2026-03-10"}});
        checkHttp(res,"Workflow lookup failed");
        const row=await res.json();
        if(row?.state!=="active" || !workflowPathMatches(row.path,t.workflow)) throw Error("Unavailable workflow");
      });
    return {pulse,hash:await fingerprint(tasks),...summary};
  }
  const {def,item} = admit(event,env,new Date(event.timestamp).getTime());
  const {role,definition} = event.payload;
  if (definition!==await definitionFingerprint(def)) throw Error("Task definition changed before dispatch");
  if (role==="claim") {
    // An immutable send reservation, not proof of delivery. Never dispatch from this instance.
    return step.do("Record dispatch reservation",{retries:{limit:0,delay:"1 second"}},async()=>({id:item.id,definition}));
  }
  const due=Date.parse(item.slot)+(def.grace || 0)*60000;
  if (due>item.stamp) await step.sleepUntil("Wait for exact business minute",new Date(due));
  const reads = {retries:{limit:2,delay:"5 seconds"},timeout:"1 minute"};
  const checkOwner = async()=>{
    if (!role) return;
    const original = await slotState(env.TASK_SLOT,item.id);
    if (role==="recheck" && unsent(original,item,definition)) {
      const takeover=await slotState(env.TASK_SLOT,"takeover-"+item.id);
      if (takeover.status!=="errored") throw Error("Takeover is not eligible for recheck");
      return;
    }
    if (role==="takeover" ? !unsent(original,item,definition) : original.status!=="errored")
      throw Error("Original is not eligible for "+role);
  };
  if (role) await step.do("Confirm original state",reads,async()=>{ await checkOwner(); return true; });
  let client;
  const connect=()=>client ??= github(env,def,request);
  const lookup=async phase=>{
    try { return await (await connect()).lookup(item); }
    catch (error) {
      if (!(error instanceof TemporaryRead) || role) throw error;
      // A saved, structured failure is the ONLY proof a recovery is permitted to try sending.
      // A generic errored/terminated Workflow, including a lost POST response, is never eligible.
      return {id:item.id,definition,conclusion:"failure",dispatch:"not_sent",phase,retryable:true,reason:error.message};
    }
  };
  let id;
  if (role!=="review" && role!=="recheck") {
    // A later empty list cannot clear an identity conflict or a denied lookup.
    // Temporary primary failures already have a durable not_sent recovery path.
    id=await step.do("Check original slot",reads,async()=>{
      try { return await lookup("original_lookup"); }
      catch (error) {
        if (error instanceof TemporaryRead) {
          client=undefined;
          throw error;
        }
        const message=error?.message;
        const safe=/^(?:Prior run identity mismatch|Duplicate slot detected|Incomplete Run lookup|Invalid or repeated Run result|Run lookup failed: [0-9]{3}|Cannot authenticate scoped application: [0-9]{3})$/.test(message);
        return {blocked:true,reason:safe ? message : "Unverifiable prior run"};
      }
    });
    if (id?.blocked) throw Error(id.reason);
    if (!id) id=await step.do("One dispatch",{retries:{limit:0,delay:"1 second"},timeout:"1 minute"},async()=>{
      await checkOwner();
      const current=await lookup("last_lookup");
      if (current) return current;
      const ensureWindow=()=>{
        const currentTime=now();
        admit(event,env,currentTime);
        if (currentTime<due) throw Error("Early clock dispatch");
      };
      ensureWindow();
      // Cloudflare create with a fixed ID rejects duplicates. Never POST if the claim
      // acknowledgement was lost, including re-entry after an interrupted write step.
      try {
        await reserve(env.TASK_SLOT,"claim-"+item.id,{task:item.task,stamp:item.stamp,definition,role:"claim"});
      } catch { return null; }
      ensureWindow();
      return (await connect()).post(item);
    });
    if (typeof id==="object" && id?.dispatch==="not_sent") {
      console.error(JSON.stringify({event:"clock_preflight_failed",...id}));
      return id;
    }
  }
  if (!id) id = await step.do("Reconcile uncertain dispatch",reads,async()=>{
    const found = await (await connect()).lookup(item);
    if (!found) throw Error("No matching run after dispatch or reservation");
    return found;
  });
  for (let i=0;i<32;i++) {
    const run = await step.do("Check run "+i,reads,async()=>(await connect()).status(id,item));
    if (run) {
      if (run.conclusion!=="success") throw Error("Run "+id+" finished: "+run.conclusion);
      const proof = await step.do("Verify required job",reads,async()=>(await connect()).verifyJob(id,run,item));
      return {id:item.id,run_id:id,run_attempt:run.attempt,job:def.job,...proof,conclusion:run.conclusion};
    }
    await step.sleep("Wait for run "+i,"1 minute");
  }
  throw Error("Run not confirmed in time: "+id);
}
