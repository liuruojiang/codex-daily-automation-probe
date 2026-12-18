// One external request per call. No hidden redirects, and the deadline covers the body too.
export class TemporaryRead extends Error {}

export function checkHttp(res, label) {
  if (!res.ok) {
    const ErrorClass = [408,425,429].includes(res.status) || res.status >= 500 ? TemporaryRead : Error;
    throw new ErrorClass(label + ": " + res.status);
  }
}

export async function readResponse(request,url,options={}) {
  const control = new AbortController();
  const timer = setTimeout(()=>control.abort(),15_000);
  let response;
  try {
    response = await request(url,{...options,signal:control.signal,redirect:"manual"});
    const {ok,status} = response;
    let body;
    if (ok && status !== 204 && typeof response.json === "function") body = await response.json();
    if (control.signal.aborted) throw new TemporaryRead("Request timed out");
    // Never return a live body to a caller or keep a signal attached to a pending read.
    return {ok,status,json:async()=>body};
  } catch (error) {
    if (control.signal.aborted || error?.name==="TimeoutError" || error?.name==="AbortError" ||
        /timed? ?out|timeout/i.test(error?.message)) throw new TemporaryRead("Request timed out");
    if (error instanceof TypeError || /network|connection reset/i.test(error?.message))
      throw new TemporaryRead("Network read failed");
    if (error instanceof SyntaxError) throw Error("Invalid response JSON");
    throw error;
  } finally {
    try {
      if (response?.body && !response.bodyUsed && !response.body.locked) await response.body.cancel();
    } catch {
      // A reset during cleanup must not mask the primary HTTP status or read error.
      console.warn(JSON.stringify({event:"clock_body_cancel_failed",status:response?.status}));
    } finally { clearTimeout(timer); }
  }
}

// Workers Free allows 50 external calls and six simultaneously establishing connections.
// Reserve the first pass for all distinct endpoints. Never replay a successful endpoint.
const LIMIT = 50;
const WIDTH = 4;
const ONCE = {retries:{limit:0,delay:"1 second"},timeout:"5 minutes"};

export async function checkTargets(tasks,step,credentials,lookup) {
  const active = tasks.filter(t=>t.enabled);
  const unique = new Map();
  for (const t of active) {
    const key = t.target + "/" + t.workflow;
    if (!unique.has(key)) unique.set(key,[]);
    unique.get(key).push(t);
  }
  let used = 0;
  const rounds = [];
  let pending = [...unique.keys()];
  for (let round=1; round<=3 && pending.length && used<LIMIT; round++) {
    if (round>1) await step.sleep("Back off failed checks "+round,"3 seconds");
    const pass = await step.do("Check registered workflows "+round,ONCE,async()=>{
      let calls = 0;
      const auth = new Map();
      const charge = () => {
        if (used + calls >= LIMIT) throw Error("External request budget exhausted");
        calls++;
      };
      const run = async key => {
        const group = unique.get(key);
        const task = group[0];
        const record = {key,ids:group.map(t=>t.id)};
        let phase = "auth";
        try {
          if (!auth.has(task.target)) auth.set(task.target,credentials(task,charge));
          const [repo,token] = await auth.get(task.target);
          phase = "lookup";
          charge();
          await lookup(task,repo,token);
          return {...record,ok:true};
        } catch (error) {
          const retryable = error instanceof TemporaryRead;
          const reason = /^(Workflow lookup failed: |Cannot authenticate scoped application: )\d{3}$/.test(error.message) ||
            ["External request budget exhausted","Invalid response JSON","Unavailable workflow",
             "Request timed out","Network read failed"].includes(error.message) ? error.message : "Check failed";
          return {...record,ok:false,retryable,phase,reason};
        }
      };
      const rows = [];
      for (let i=0;i<pending.length;i+=WIDTH)
        rows.push(...await Promise.all(pending.slice(i,i+WIDTH).map(run)));
      return {calls,rows};
    });
    rounds.push(pass);
    used += pass.calls;
    pending = pass.rows.filter(row=>row.retryable).map(row=>row.key);
  }
  const final = new Map(rounds.flatMap(r=>r.rows.map(row=>[row.key,row])));
  const failed = [...final.values()].filter(row=>!row.ok);
  const summary = {count:active.length,targets:unique.size,calls:used,rounds};
  if (failed.length) {
    console.error(JSON.stringify({event:"clock_pulse_failed",...summary}));
    throw Error("Workflow verification failed: "+failed.map(row=>row.ids.join("+")+" "+row.reason).join(", ") +
      (used===LIMIT ? " (external budget exhausted)" : ""));
  }
  return summary;
}
