/**
 * Indicators over a period of local creation dates (§8.11).
 */

import { businessSecondsBetween } from '../calendar/business-clock.mjs';
import { MetricsTally } from '../format/metrics-tally.mjs';
import { SUPPORT_ERROR_CODES, refuseWhen } from '../shared/errors.mjs';
import { ticketsInIdOrder } from '../state/org-state.mjs';
import { parseCivilDate } from '../time/civil-calendar.mjs';
import { localDayOf } from '../time/instants.mjs';
import { validateArguments } from '../validation/arguments-validator.mjs';
import { METRICS_SCHEMA } from '../validation/query-schemas.mjs';

/** Longest accepted period, in days. */
export const MAX_METRICS_DAYS = 366;

/**
 * Business seconds from creation to first response, or null.
 * @param {TicketRecord} ticket
 * @param {BusinessCalendar} calendar
 * @returns {number | null}
 */
export function firstResponseDelay(ticket, calendar) {
  if (ticket.first_response_at === null) {
    return null;
  }
  return businessSecondsBetween(calendar, ticket.created_at, ticket.first_response_at, []);
}

/**
 * `support.metrics`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function computeMetrics(context, args) {
  const input = validateArguments(args, METRICS_SCHEMA);
  const fromDay = parseCivilDate(input.from);
  const toDay = parseCivilDate(input.to);
  refuseWhen(toDay - fromDay + 1 > MAX_METRICS_DAYS, SUPPORT_ERROR_CODES.OUT_OF_RANGE, 'period too long');
  const orgState = context.orgState(input.org);
  const evaluator = context.slaEvaluator(orgState);
  const tally = new MetricsTally();
  for (const ticket of ticketsInIdOrder(orgState)) {
    const createdDay = localDayOf(ticket.created_at, orgState.utc_offset_minutes);
    if (createdDay >= fromDay && createdDay <= toDay) {
      const sla = evaluator.evaluate(ticket, context.now);
      tally.add(ticket, sla, firstResponseDelay(ticket, evaluator.calendar));
    }
  }
  return { ok: true, from: input.from, to: input.to, ...tally.render() };
}
