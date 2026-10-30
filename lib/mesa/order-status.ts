/** Kitchen stages only advance. A late poll must not undo a newer status or hide a new order. */
export type StatusOrder = { id: string; number: number; status: string; updated_at: string };
export type StatusSnapshot<T extends StatusOrder> = { orders: T[]; checked_at: string };
const stage = (status: string) => ["received", "preparing", "ready", "delivered"].indexOf(status);
const timestamp = (value: string) => Number.isFinite(Date.parse(value)) ? Date.parse(value) : 0;
export function mergeOrderStatus<T extends StatusOrder>(previous: StatusSnapshot<T> | null, incoming: StatusSnapshot<T>): StatusSnapshot<T> {
  if (!previous) return { ...incoming, orders: [...incoming.orders].sort((a,b)=>b.number-a.number) };
  const orders = new Map(previous.orders.map(order => [order.id, order]));
  for (const order of incoming.orders) {
    const old = orders.get(order.id);
    if (!old || stage(order.status) > stage(old.status) || (stage(order.status) === stage(old.status) && timestamp(order.updated_at) >= timestamp(old.updated_at))) orders.set(order.id, order);
  }
  return {
    orders: [...orders.values()].sort((a,b)=>b.number-a.number),
    checked_at: timestamp(incoming.checked_at) >= timestamp(previous.checked_at) ? incoming.checked_at : previous.checked_at,
  };
}
