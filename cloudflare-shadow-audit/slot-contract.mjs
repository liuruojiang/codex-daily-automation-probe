const SHA = /^[0-9a-f]{64}$/;

export function updateSlot(state, request, now, config) {
  const {action, owner, fence, artifactSha} = request;
  if (state.final) {
    if (action === "complete" && (owner !== state.owner || fence !== state.fence ||
        artifactSha !== state.final.artifactSha)) return {status: "conflict"};
    return {status: "complete", fence: state.fence, final: state.final};
  }
  if (action === "state") return {status: state.owner && state.expires > now ? "leased" : "unclaimed"};
  if (now < config.opens || now >= config.closes) return {status: "outside_slot"};
  if (action === "claim") {
    if (request.admitted !== true || typeof owner !== "string" || !owner.length || owner.length > 96) {
      return {status: "not_admitted"};
    }
    if (state.owner && state.expires > now) {
      return state.owner === owner ? {status: "claimed", fence: state.fence, expires: state.expires} :
        {status: "busy", expires: state.expires};
    }
    const next = {owner, fence: (state.fence || 0) + 1, expires: Math.min(now + config.lease, config.closes)};
    return {status: "claimed", fence: next.fence, expires: next.expires, next};
  }
  if (!state.owner || !Number.isSafeInteger(state.fence) || state.owner !== owner ||
      state.fence !== fence || state.expires <= now) return {status: "stale_owner"};
  if (action === "complete" && typeof artifactSha === "string" && SHA.test(artifactSha)) {
    const final = {artifactSha, recordedAt: now};
    return {status: "complete", fence, final, next: {...state, final}};
  }
  if (action === "release") {
    return {status: "released", next: {fence}};
  }
  return {status: "invalid"};
}
