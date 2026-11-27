import { addToResolutionAverage, emptyResolutionAverage, resolutionAverageValue } from '../common/resolution-average.mjs';

/** Counters of support workload for a group of tickets (doc §5.4). */

/** Counted fields, in output order. */
export const WORKLOAD_COUNT_FIELDS = Object.freeze(['tickets', 'active', 'resolved', 'cancelled', 'breached', 'escalated']);

/** Status → workload bucket. */
export const STATUS_BUCKETS = Object.freeze({
  new: 'active',
  open: 'active',
  pending: 'active',
  resolved: 'resolved',
  closed: 'resolved',
  cancelled: 'cancelled',
});

/** @returns {object} an empty tally */
export function emptyWorkloadTally() {
  const tally = { average: emptyResolutionAverage() };
  for (const field of WORKLOAD_COUNT_FIELDS) tally[field] = 0;
  return tally;
}

/** Counts one ticket. */
export function addTicketToWorkload(tally, ticket) {
  tally.tickets += 1;
  tally[STATUS_BUCKETS[ticket.status]] += 1;
  if (!ticket.sla_met) tally.breached += 1;
  if (ticket.escalation_level > 0) tally.escalated += 1;
  addToResolutionAverage(tally.average, ticket);
}

/** Public counters of a tally plus its average resolution time. */
export function workloadTallyView(tally) {
  const view = {};
  for (const field of WORKLOAD_COUNT_FIELDS) view[field] = tally[field];
  view.avg_resolution_minutes = resolutionAverageValue(tally.average);
  return view;
}
