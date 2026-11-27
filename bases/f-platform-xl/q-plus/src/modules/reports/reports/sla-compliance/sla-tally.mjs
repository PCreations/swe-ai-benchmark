import { basisPointsOrNull } from '../../shared/rounding.mjs';
import { addToResolutionAverage, emptyResolutionAverage, resolutionAverageValue } from '../common/resolution-average.mjs';

/** Counters of SLA compliance for a group of tickets (doc §5.3). */

/** Counted fields, in output order. */
export const SLA_COUNT_FIELDS = Object.freeze([
  'tickets', 'first_response_met', 'first_response_breached', 'resolution_met', 'resolution_breached', 'sla_met',
]);

/** @returns {object} an empty tally */
export function emptySlaTally() {
  const tally = { average: emptyResolutionAverage() };
  for (const field of SLA_COUNT_FIELDS) tally[field] = 0;
  return tally;
}

/** Counts one ticket. States `running`, `paused` and `cancelled` are counted nowhere. */
export function addTicketToSlaTally(tally, ticket) {
  tally.tickets += 1;
  if (ticket.first_response_state === 'met') tally.first_response_met += 1;
  if (ticket.first_response_state === 'breached') tally.first_response_breached += 1;
  if (ticket.resolution_state === 'met') tally.resolution_met += 1;
  if (ticket.resolution_state === 'breached') tally.resolution_breached += 1;
  if (ticket.sla_met) tally.sla_met += 1;
  addToResolutionAverage(tally.average, ticket);
}

/** Tally of a list of tickets. */
export function tallySlaTickets(tickets) {
  const tally = emptySlaTally();
  for (const ticket of tickets) addTicketToSlaTally(tally, ticket);
  return tally;
}

/** Public fields of a tally, with the ratios computed on its own counts. */
export function slaTallyView(tally) {
  const view = {};
  for (const field of SLA_COUNT_FIELDS) view[field] = tally[field];
  view.compliance_bp = basisPointsOrNull(tally.sla_met, tally.tickets);
  view.avg_resolution_minutes = resolutionAverageValue(tally.average);
  return view;
}
