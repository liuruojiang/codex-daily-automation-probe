import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";

const script = await readFile(new URL("../cloudflare-workers/microcap-post-close-trigger/worker.js", import.meta.url));
const {checkOpeningHealth, signOpeningHandoff} = await import("data:text/javascript;base64," + script.toString("base64"));
const openings = new Set(JSON.parse(process.argv[2]));
const rows = [];
for (let day = Date.UTC(2027, 0, 1); day < Date.UTC(2028, 0, 1); day += 86400000) {
  const session = new Date(day).toISOString().slice(0, 10);
  const output = {session, as_of: session + "T09:11:00+08:00", packet: "ABSENT"};
  const env = {
    ASHARE_GITHUB_TOKEN: "fixture", MICROCAP_ARCHIVE_HMAC_V1: "a".repeat(64),
    QUANT_CLOUD_SLOT: {get: async () => ({status: async () => ({status:"complete", output})})}
  };
  for (const minute of [25, 40]) {
    let calls = 0;
    await checkOpeningHealth(env, Date.parse(session + "T09:" + minute + ":00+08:00"), async (url, options) => {
      if (options.method !== "POST") return Response.json({total_count:0, artifacts:[]});
      const {inputs} = JSON.parse(options.body);
      assert.equal(inputs.alert_only, true);
      assert.equal(inputs.session, session);
      assert.equal(inputs.dispatch_key, "microcap-intraday-" + session);
      assert.equal(JSON.parse(inputs.packet).state, "ABSENT");
      assert.equal(inputs.proof, await signOpeningHandoff(env, inputs.dispatch_key, inputs.packet, "{}", "MICROCAP_ARCHIVE_HMAC_V1"));
      calls++;
      return new Response(null, {status:204});
    });
    assert.equal(calls, Number(minute === 40 && openings.has(session)), session + " at 09:" + minute);
    if (calls) rows.push(session);
  }
}
assert.deepEqual(rows, Array.from(openings));
console.log("PASS 730 empty-index checks, 27 authenticated 09:40 rechecks, no additional ordinary-day dispatch");
