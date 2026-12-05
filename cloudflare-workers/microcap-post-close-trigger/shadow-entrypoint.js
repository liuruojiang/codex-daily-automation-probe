import { WorkflowEntrypoint } from "cloudflare:workers";
import { NonRetryableError } from "cloudflare:workflows";
import worker, { dispatchLeguleguShadow } from "./worker.js";

const INSTANCE = "icim-legulegu-shadow-20261207";
const RUN_AT = "2026-12-07T11:30:00.000Z";
const CUTOFF = "2026-12-07T11:50:00.000Z";

export class IcimLeguleguShadow extends WorkflowEntrypoint {
  async run(event, step) {
    if (event.instanceId !== INSTANCE) throw new NonRetryableError("Unknown ICIM shadow instance");

    const deadline = await step.do("Validate shadow window", async () => {
      const now = new Date().toISOString();
      if (now >= CUTOFF) throw new NonRetryableError("ICIM shadow window has expired");
      return now < RUN_AT ? RUN_AT : null;
    });
    if (deadline) await step.sleepUntil("Wait until Beijing 19:30", new Date(deadline));

    return await step.do("Dispatch hosted Playwright", {
      retries: { limit: 0, delay: "1 second" },
      timeout: "2 minutes",
    }, async () => {
      const releasedAt = new Date().toISOString();
      if (releasedAt < RUN_AT || releasedAt >= CUTOFF) {
        throw new NonRetryableError("ICIM shadow release was outside the window");
      }
      await dispatchLeguleguShadow(this.env, Date.parse(RUN_AT), releasedAt);
      return {
        dispatch_key: INSTANCE,
        expected_date: "2026-12-07",
        scheduled_at: RUN_AT,
        dispatched_at: releasedAt,
        accepted_at: new Date().toISOString(),
      };
    });
  }
}

export default worker;
