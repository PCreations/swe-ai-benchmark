import { groupFor } from '../../shared/collections.mjs';
import { byNumberDescending, compareCodePoints, thenBy } from '../../shared/ordering.mjs';
import { roundHalfUp } from '../../shared/rounding.mjs';
import { isWithinCreationBounds } from './support-workload-params.mjs';
import { addTicketToWorkload, emptyWorkloadTally, workloadTallyView } from './workload-tally.mjs';

/** Rows and totals of `reports.support_workload` (doc §5.4). */

/**
 * Ascending order on the assignee name.
 * @param {{ assignee: string }} a
 * @param {{ assignee: string }} b
 */
export function compareAssignee(a, b) {
  return compareCodePoints(a.assignee, b.assignee);
}

/** Sort key → comparator of assigned rows. */
export const WORKLOAD_COMPARATORS = Object.freeze({
  assignee: compareAssignee,
  active: thenBy(byNumberDescending('active'), compareAssignee),
  breached: thenBy(byNumberDescending('breached'), compareAssignee),
});

/** Sorts assigned rows by the requested key; the unassigned row is always last. */
export function sortWorkloadRows(rows, sort) {
  const assigned = rows.filter((row) => row.assignee !== null).sort(WORKLOAD_COMPARATORS[sort]);
  const unassigned = rows.filter((row) => row.assignee === null);
  return [...assigned, ...unassigned];
}

/**
 * One row per current assignee (null included) having at least one ticket.
 * @returns {object[]} unsorted rows
 */
export function buildWorkloadRows(tickets) {
  const groups = new Map();
  for (const ticket of tickets) addTicketToWorkload(groupFor(groups, ticket.assignee, emptyWorkloadTally), ticket);
  return [...groups.entries()].map(([assignee, tally]) => ({
    assignee,
    ...workloadTallyView(tally),
    share_bp: roundHalfUp(tally.tickets * 10000, tickets.length),
  }));
}

/** @param {{ org: string, at: string }} context */
export function computeSupportWorkload(params, sources, context) {
  const tickets = sources.support
    .tickets(context.org, context.at)
    .filter((ticket) => isWithinCreationBounds(ticket.created_date, params));
  const totals = emptyWorkloadTally();
  for (const ticket of tickets) addTicketToWorkload(totals, ticket);
  return {
    rows: sortWorkloadRows(buildWorkloadRows(tickets), params.sort),
    sections: {},
    totals: workloadTallyView(totals),
  };
}
