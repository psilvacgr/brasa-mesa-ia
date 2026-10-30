/** Visual priorities are derived from the first request, never the last reminder. */
export type PriorityCall = {
  id: string;
  status: string;
  created_at: string;
  updated_at?: string;
  request_count?: number;
  last_requested_at?: string;
};
export const CALL_WARNING_SECONDS = 120;
export const CALL_ALERT_SECONDS = 300;
export function callAttention(call: PriorityCall, at = Date.now()) {
  const created = Date.parse(call.created_at);
  const ageSeconds = Number.isFinite(created) ? Math.max(0, Math.floor((at - created) / 1000)) : 0;
  const requestCount = Number.isInteger(call.request_count) && Number(call.request_count) > 0 ? Number(call.request_count) : 1;
  const active = call.status !== "done";
  const repeated = active && requestCount >= 2;
  const level = !active ? "done" : repeated ? "urgent" : ageSeconds >= CALL_ALERT_SECONDS ? "alert" : ageSeconds >= CALL_WARNING_SECONDS ? "warning" : "normal";
  const rank = level === "urgent" ? 3 : level === "alert" ? 2 : level === "warning" ? 1 : 0;
  const elapsed = active ? ageSeconds : Number.isFinite(created) && Number.isFinite(Date.parse(call.updated_at || "")) ? Math.max(0, Math.floor((Date.parse(call.updated_at!) - created) / 1000)) : ageSeconds;
  const duration = elapsed < 60 ? `${elapsed}s` : `${Math.floor(elapsed / 60)}min ${String(elapsed % 60).padStart(2, "0")}s`;
  return {active, repeated, requestCount, ageSeconds, level, rank, duration};
}
export function sortCalls<T extends PriorityCall>(calls: T[], at = Date.now()): T[] {
  return [...calls].sort((a, b) => {
    const left = callAttention(a, at), right = callAttention(b, at);
    if (left.active !== right.active) return left.active ? -1 : 1;
    if (left.repeated !== right.repeated) return left.repeated ? -1 : 1;
    // Among active calls retain the queue's original arrival order.
    if (left.active) return (Date.parse(a.created_at) || 0) - (Date.parse(b.created_at) || 0) || a.id.localeCompare(b.id);
    return (Date.parse(b.updated_at || b.created_at) || 0) - (Date.parse(a.updated_at || a.created_at) || 0) || a.id.localeCompare(b.id);
  });
}
export type AttentionSnapshot = { count: number; rank: number; active: boolean };
/** Returns a single chime decision for a batch, retaining peaks to avoid repeated alerts. */
export function observeCallAttention(calls: PriorityCall[], previous: Map<string, AttentionSnapshot>, at = Date.now(), initialized = true) {
  const next = new Map(previous);
  let shouldNotify = false;
  for (const call of calls) {
    const attention = callAttention(call, at), old = previous.get(call.id);
    if (initialized && attention.active && (!old || attention.requestCount > old.count || attention.rank > old.rank)) shouldNotify = true;
    next.set(call.id, { count: Math.max(attention.requestCount, old?.count || 0), rank: Math.max(attention.rank, old?.rank || 0), active: attention.active });
  }
  return {next, shouldNotify};
}
