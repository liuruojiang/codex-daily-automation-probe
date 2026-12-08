import assert from "node:assert/strict";
import {test} from "node:test";
import {updateSlot} from "./slot-contract.mjs";

const config = {opens: 1000, closes: 1100, lease: 20};
const now = 1050;
const a = "primary";
const b = "backup";
const sha = "1".repeat(64);
const claim = (owner, admitted = true) => ({action: "claim", owner, admitted});
const complete = (owner, fence, artifactSha = sha) => ({action: "complete", owner, fence, artifactSha});
const first = updateSlot({}, claim(a), now, config);

test("no owner cannot finalize or release a slot", () => {
  assert.equal(updateSlot({}, {action: "complete", artifactSha: sha}, now, config).status, "stale_owner");
  assert.equal(updateSlot({}, {action: "release"}, now, config).status, "stale_owner");
});
test("queued primary does not suppress a ready backup", () => {
  assert.equal(updateSlot({}, claim(a, false), now, config).status, "not_admitted");
  assert.equal(updateSlot({}, claim(b), now, config).status, "claimed");
});
test("same owner retry does not extend its lease", () => {
  assert.equal(updateSlot(first.next, claim(a), now + 10, config).expires, first.expires);
  assert.equal(updateSlot(first.next, claim(b), now + 10, config).status, "busy");
});
test("an expired owner at exact lease boundary can no longer commit", () => {
  assert.equal(updateSlot(first.next, complete(a, first.fence), first.expires, config).status, "stale_owner");
  const next = updateSlot(first.next, claim(b), first.expires, config);
  assert.equal(next.fence, first.fence + 1);
  assert.equal(updateSlot(next.next, complete(a, first.fence), first.expires, config).status, "stale_owner");
});
test("completion is immutable and identical caller retry can verify it", () => {
  const done = updateSlot(first.next, complete(a, first.fence), now + 1, config);
  assert.equal(updateSlot(done.next, complete(a, first.fence), now + 2, config).final.recordedAt, now + 1);
  assert.equal(updateSlot(done.next, complete(a, first.fence, "2".repeat(64)), now + 2, config).status, "conflict");
  assert.equal(updateSlot(done.next, complete(b, first.fence), now + 2, config).status, "conflict");
});
test("identity is protected upon release rather than reset", () => {
  const done = updateSlot(first.next, {action: "release", owner: a, fence: first.fence}, now + 1, config);
  assert.equal(updateSlot(done.next, claim(a), now + 2, config).fence, first.fence + 1);
});
test("close boundary is not admissible and late completion is blocked", () => {
  assert.equal(updateSlot({}, claim(b), config.closes, config).status, "outside_slot");
  const next = updateSlot({}, claim(b), config.closes - 1, config);
  assert.equal(next.expires, config.closes);
  assert.equal(updateSlot(next.next, complete(b, next.fence), config.closes, config).status, "outside_slot");
});
