import { WorkflowEntrypoint } from "cloudflare:workers";
import { routeClock } from "./task-clock.mjs";

// Retain a queryable receipt only for ticks with actual work.
export class RecoveryClock extends WorkflowEntrypoint {
  async run(event, step) {
    const {stamp,rows} = event.payload;
    if (event.instanceId !== "audit-"+stamp || !Array.isArray(rows)) throw Error("Invalid audit");
    return step.do("Record reconciliation",async()=>({stamp,rows}));
  }
}
export default {scheduled:routeClock(null,true)};
