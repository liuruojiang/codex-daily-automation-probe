import { WorkflowEntrypoint } from "cloudflare:workers";
import { NonRetryableError } from "cloudflare:workflows";
import { runNavContinuation } from "./icim-nav-continuation.js";
import worker, { dispatchLeguleguDaily, dispatchLeguleguShadow, requireLeguleguDailyReceipt, quantCloudSlot, quantCloudRequests, dispatchQuantCloudSlot, icimPreopenSlot, findIcimPreopen, dispatchIcimPreopen, quantReadOnlyRepairSlot, reconcileCloudRepairs, quantCutoverAuditSlot, runQuantCutoverAudit, openingFreezeSlot, freezeOpening, sealOpeningQuotes } from "./worker.js";

const DISPATCH_KEY = "icim-legulegu-shadow-20261207";
const INSTANCE = DISPATCH_KEY + "-r2";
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
      const dispatch = await dispatchLeguleguShadow(this.env, Date.parse(RUN_AT), releasedAt);
      return {
        dispatch_key: DISPATCH_KEY,
        expected_date: "2026-12-07",
        scheduled_at: RUN_AT,
        dispatched_at: releasedAt,
        accepted_at: new Date().toISOString(),
        ...dispatch,
      };
    });
  }
}

export class IcimLeguleguDaily extends WorkflowEntrypoint {
  async run(event, step) {
    const scheduledTime = event.payload?.scheduledTime;
    if (!Number.isSafeInteger(scheduledTime)) throw new NonRetryableError("Invalid valuation slot");
    const slot = new Date(scheduledTime);
    const date = slot.toISOString().slice(0, 10);
    if (slot.toISOString() !== date + "T11:30:00.000Z" ||
        slot.getUTCDay() === 0 || slot.getUTCDay() === 6 ||
        event.instanceId !== "icim-legulegu-valuation-" + date) {
      throw new NonRetryableError("Unexpected ICIM valuation instance");
    }

    const released = await step.do("Dispatch scheduled valuation", {
      retries: { limit: 0, delay: "1 second" },
      timeout: "2 minutes",
    }, async () => {
      const releasedAt = new Date().toISOString();
      const dispatch = await dispatchLeguleguDaily(this.env, scheduledTime, releasedAt);
      return { expected_date: date, scheduled_at: slot.toISOString(), dispatched_at: releasedAt,
        accepted_at: new Date().toISOString(), ...dispatch };
    });
    await step.sleepUntil("Wait for the publication receipt", new Date(scheduledTime + 21 * 60 * 1000));
    const receiptId = await step.do("Confirm the GitHub publication receipt", {
      retries: { limit: 2, delay: "10 seconds" }, timeout: "1 minute",
    }, () => requireLeguleguDailyReceipt(this.env, released.github_run_id, date, released.dispatched_at));
    return { ...released, github_receipt_id: receiptId };
  }
}

export class IcimFix12Nav extends WorkflowEntrypoint {
  async run(event, step) {
    return runNavContinuation(event, step, this.env, (message) => new NonRetryableError(message));
  }
}

export class QuantCloudSlot extends WorkflowEntrypoint {
  async run(event, step) {
    const stamp = event.payload?.scheduledTime;
    const freeze = this.env.MICROCAP_OPEN_FREEZE_ENABLED === "true" && openingFreezeSlot(stamp);
    if (freeze && freeze.id === event.instanceId) {
      const sealed = await step.do("Freeze the opening decision", {
        retries: {limit: 0, delay: "1 second"}, timeout: "3 minutes",
      }, () => freezeOpening(this.env, freeze));
      return sealOpeningQuotes(sealed, step);
    }
    const audit = quantCutoverAuditSlot(stamp);
    if (audit && event.instanceId === audit.id) {
      if (Date.now() < audit.due) await step.sleepUntil("Wait for the original receipt window", new Date(audit.due));
      return step.do("Reconcile the original hosted cloud audit", {
        retries: { limit: 0, delay: "1 second" }, timeout: "2 minutes",
      }, () => runQuantCutoverAudit(this.env, audit));
    }
    const repair = quantReadOnlyRepairSlot(stamp);
    if (repair && event.instanceId === repair.id) {
      return reconcileCloudRepairs(step, this.env, repair);
    }
    const preopen = icimPreopenSlot(stamp);
    if (preopen && stamp === preopen.scheduledTime && event.instanceId === preopen.id) {
      const existing = await step.do("Find original IC/IM preopen", {
        retries: { limit: 5, delay: "1 minute" }, timeout: "20 seconds",
      }, () => findIcimPreopen(this.env, preopen));
      if (existing) return existing;
      return step.do("Reconcile and dispatch original IC/IM preopen", {
        retries: { limit: 0, delay: "1 second" }, timeout: "2 minutes",
      }, () => dispatchIcimPreopen(this.env, preopen));
    }
    const slot = quantCloudSlot(stamp);
    if (!slot || event.instanceId !== slot.id) {
      throw new NonRetryableError("Invalid original quant cloud slot identity");
    }
    const requests = quantCloudRequests(slot.phase, this.env);
    const outcomes = await Promise.allSettled(requests.map(([workflow, inputs]) =>
      step.do("Dispatch original " + workflow, { retries: { limit: 0, delay: "1 second" }, timeout: "2 minutes" },
        async () => {
          const now = Date.now();
          if (now < stamp || now >= stamp + 8 * 60_000) {
            throw new NonRetryableError("Original quant cloud dispatch window has expired");
          }
          await dispatchQuantCloudSlot(this.env, workflow, inputs, stamp);
          return { workflow, ...slot, accepted_at: new Date().toISOString() };
        })));
    const errors = outcomes.filter(value => value.status === "rejected");
    if (errors.length) throw new AggregateError(errors.map(error => error.reason), "Original quant cloud slot needs reconciliation");
    return outcomes.map(value => value.value);
  }
}
import { routeClock, earlySlotId } from "./task-clock.mjs";
import { closeScanId, recoverCloses, withCloseScan } from "./close-recovery.mjs";
import { executeSlot } from "./task-dispatch.mjs";

export class RegisteredTaskSlot extends WorkflowEntrypoint {
  async run(event, step) {
    if (event.payload?.closeScan !== undefined) {
      const stamp = event.payload.closeScan;
      if (closeScanId(stamp)!==event.instanceId || !this.env.TASK_REGISTRY)
        throw new NonRetryableError("Invalid close scan identity");
      return step.do("Reconcile unpaid close tickets", {
        retries:{limit:0,delay:"1 second"}, timeout:"3 minutes"
      }, async () => {
        const result=await recoverCloses(this.env,stamp);
        if (result.status==="partial" || result.status==="skipped")
          console.error(JSON.stringify({event:"close_recovery_incomplete",stamp,...result}));
        return {stamp,...result};
      });
    }
    if (event.payload?.earlyStamp !== undefined) {
      const stamp=event.payload.earlyStamp;
      const id=earlySlotId(stamp);
      if (!id || id!==event.instanceId) throw new NonRetryableError("Invalid early slot identity");
      // Never replay a POST whose acknowledgement may have been lost.
      await step.do("Dispatch original early slot", {
        retries:{limit:0,delay:"1 second"}, timeout:"6 minutes"
      }, async () => {
        if (Date.now()<stamp || Date.now()>=stamp+15*60000) throw new NonRetryableError("Expired early slot");
        await earlyClose(this.env,stamp);
        return {id};
      });
      return {id};
    }
    return executeSlot(event, this.env, step);
  }
}

import { earlyClose } from "./worker.js";
export default { ...worker, scheduled: withCloseScan(routeClock(worker)) };
