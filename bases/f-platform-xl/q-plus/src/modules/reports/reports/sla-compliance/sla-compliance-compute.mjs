import { groupFor } from '../../shared/collections.mjs';
import { compareCodePoints } from '../../shared/ordering.mjs';
import { isMonthInParams } from '../common/period-params.mjs';
import { PRIORITY_ORDER } from './sla-compliance-params.mjs';
import { slaTallyView, tallySlaTickets } from './sla-tally.mjs';

/** Rows, subtotals and totals of `reports.sla_compliance` (doc §5.3). */

/**
 * Tickets of the population: creation month in the interval and, if given,
 * of the current priority.
 */
export function selectSlaTickets(tickets, params) {
  return tickets.filter(
    (ticket) =>
      isMonthInParams(ticket.created_month, params) && (params.priority === null || ticket.priority === params.priority),
  );
}

/**
 * Order: month ascending, then priority low, normal, high, urgent.
 * @param {{ month: string, priority: string }} a
 * @param {{ month: string, priority: string }} b
 */
export function compareMonthPriority(a, b) {
  const byMonth = compareCodePoints(a.month, b.month);
  if (byMonth !== 0) return byMonth;
  return PRIORITY_ORDER.indexOf(a.priority) - PRIORITY_ORDER.indexOf(b.priority);
}

/** One row per (creation month, priority) having at least one ticket. */
export function buildSlaRows(tickets) {
  const groups = new Map();
  for (const ticket of tickets) {
    const key = `${ticket.created_month}\u0000${ticket.priority}`;
    groupFor(groups, key, () => ({ month: ticket.created_month, priority: ticket.priority, tickets: [] })).tickets.push(ticket);
  }
  const rows = [...groups.values()].map((group) => ({
    month: group.month,
    priority: group.priority,
    ...slaTallyView(tallySlaTickets(group.tickets)),
  }));
  return rows.sort(compareMonthPriority);
}

/** One subtotal per month present, by month ascending. */
export function buildSlaMonthSubtotals(tickets) {
  const byMonth = new Map();
  for (const ticket of tickets) groupFor(byMonth, ticket.created_month, () => []).push(ticket);
  const months = [...byMonth.keys()].sort(compareCodePoints);
  return months.map((month) => ({ month, ...slaTallyView(tallySlaTickets(byMonth.get(month))) }));
}

/** @param {{ org: string, at: string }} context */
export function computeSlaCompliance(params, sources, context) {
  const tickets = selectSlaTickets(sources.support.tickets(context.org, context.at), params);
  return {
    rows: buildSlaRows(tickets),
    sections: { by_month: buildSlaMonthSubtotals(tickets) },
    totals: slaTallyView(tallySlaTickets(tickets)),
  };
}
