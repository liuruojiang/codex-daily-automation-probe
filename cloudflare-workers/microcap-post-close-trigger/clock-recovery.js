import { WorkflowEntrypoint } from "cloudflare:workers";
import { routeClock } from "./task-clock.mjs";

// Retain a queryable receipt only for ticks with actual work.
export class RecoveryClock extends WorkflowEntrypoint {
  async run(event, step) {
    const {stamp,rows} = event.payload;
    if (!Number.isSafeInteger(stamp) || event.instanceId !== "audit-"+stamp ||
        !Array.isArray(rows) || !rows.length ||
        !rows.every(row => typeof row?.id === "string" && typeof row.mode === "string" &&
          typeof row.result === "string")) throw Error("Invalid audit");
    const failed = rows.filter(row=>row.result==="failed").map(row=>row.id);
    if (failed.length) console.error(JSON.stringify({event:"clock_reconciliation_failed",stamp,failed}));
    // The outer Workflow completed recording the receipt. It doesn't assert business success.
    return step.do("Record reconciliation",async()=>({stamp,rows,ok:failed.length===0,failed}));
  }
}
export default {scheduled:routeClock(null,true)};
