import { DurableObject, WorkflowEntrypoint } from "cloudflare:workers";
import { NonRetryableError } from "cloudflare:workflows";
import { updateSlot } from "./slot-contract.mjs";

export class ShadowSlot extends DurableObject {
  async update(config, request) {
    return this.ctx.storage.transaction(async txn => {
      const slot = await txn.get("slot");
      if (slot && JSON.stringify(slot.config) !== JSON.stringify(config)) return {status: "config_conflict"};
      const {next, ...reply} = updateSlot(slot?.state || {}, request, Date.now(), config);
      if (next) await txn.put("slot", {config, state: next});
      return reply;
    });
  }
}

const SHA_A = "a".repeat(64), SHA_B = "b".repeat(64);

function assert(check, msg) {
  if (!check) throw new NonRetryableError(msg);
}

export class SlotAudit extends WorkflowEntrypoint {
  async run(event, step) {
    if (event.instanceId !== "shadow-slot-audit-20261208-v2") throw new NonRetryableError("unexpected audit instance");
    const baseline = await step.do("Pin isolated slot", async () => Date.now());
    const namespace = this.env.SHADOW_SLOTS;
    const slot = namespace.get(namespace.idFromName(event.instanceId + "/race"));
    const recovery = namespace.get(namespace.idFromName(event.instanceId + "/recovery"));
    const duration = 5000;
    const config = {opens: baseline - 1000, closes: baseline + 120000, lease: duration};
    const race = await step.do("Exercise two simultaneous admitted runners", {retries: {limit: 0, delay: "1 second"}}, async () => {
      const unowned = await slot.update(config, {action: "complete", artifactSha: SHA_B});
      assert(unowned.status === "stale_owner", "unowned task wrote a result");
      const queued = await slot.update(config, {action: "claim", owner: "queued-primary", admitted: false});
      assert(queued.status === "not_admitted", "queued runner fenced off an available slot");
      const owners = ["main-runner", "backup-runner"];
      const replies = await Promise.all(owners.map(owner => slot.update(config, {action: "claim", owner, admitted: true})));
      const i = replies.findIndex(r => r.status === "claimed");
      assert(i >= 0 && replies[1-i].status === "busy", "race admitted more or fewer than one runner");
      const done = await slot.update(config, {action: "complete", owner: owners[i], fence: replies[i].fence, artifactSha: SHA_A});
      assert(done.status === "complete", "could not complete winning run");
      const duplicate = await slot.update(config, {action: "complete", owner: owners[1-i], fence: replies[i].fence, artifactSha: SHA_B});
      assert(duplicate.status === "conflict", "loser overwrote original result");
      return {unowned: unowned.status, queued: queued.status, claims: replies.map(r => r.status), final: done.final, duplicate: duplicate.status};
    });
    const interrupted = await step.do("Start producer without completing its checkpoint", async () => {
      const prior = await recovery.update(config, {action: "claim", owner: "expired", admitted: true});
      assert(prior.status === "claimed", "initial lease missing");
      return prior;
    });
    await step.sleepUntil("Expire interrupted producer lease", new Date(interrupted.expires + 800));
    const resumed = await step.do("Fence stale result and verify completion retry", {retries: {limit: 0, delay: "1 second"}}, async () => {
      const next = await recovery.update(config, {action: "claim", owner: "replacement", admitted: true});
      assert(next.status === "claimed" && next.fence === interrupted.fence + 1, "resume did not advance fence");
      const late = await recovery.update(config, {action: "complete", owner: "expired", fence: interrupted.fence, artifactSha: SHA_A});
      assert(late.status === "stale_owner", "interrupted producer overwrote replacement");
      const command = {action: "complete", owner: "replacement", fence: next.fence, artifactSha: SHA_B};
      const [one, two] = await Promise.all([recovery.update(config, command), recovery.update(config, command)]);
      assert(one.status === "complete" && two.status === "complete" &&
             one.final.recordedAt === two.final.recordedAt, "completion retry changed evidence");
      const changedConfig = await recovery.update({...config, closes: config.closes + 1000}, {action: "state"});
      assert(changedConfig.status === "config_conflict", "identical key allowed a different deadline");
      return {priorFence: interrupted.fence, replacementFence: next.fence, late: late.status,
              retryIsIdentical: true, configurationConflict: changedConfig.status, final: one.final};
    });
    return {race, resumed, productionWrites: false, scheduler: "cloudflare"};
  }
}

export default {fetch() { return new Response(null, {status: 404}); }};
