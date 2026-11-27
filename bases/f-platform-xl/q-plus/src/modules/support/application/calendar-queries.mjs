/**
 * Configuration read (§7.5).
 */

import { renderCalendarView } from '../format/calendar-view.mjs';
import { validateArguments } from '../validation/arguments-validator.mjs';
import { GET_CALENDAR_SCHEMA } from '../validation/config-schemas.mjs';

/**
 * `support.get_calendar`: calendar, holidays and the four policies.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function getCalendar(context, args) {
  const input = validateArguments(args, GET_CALENDAR_SCHEMA);
  return { ok: true, ...renderCalendarView(input.org, context.orgState(input.org)) };
}
