/**
 * Maps every documented operation name to its application service and turns
 * documented errors into failure responses.
 */

import { isSupportError, toFailureResponse } from '../shared/errors.mjs';
import { addHoliday, removeHoliday, setCalendar, setSlaPolicy } from './calendar-commands.mjs';
import { getCalendar } from './calendar-queries.mjs';
import { addComment, listComments } from './comment-commands.mjs';
import { escalateTicket, runEscalations } from './escalation-commands.mjs';
import { computeMetrics } from './metrics-query.mjs';
import { isDocumentedSupportError } from './operation-catalog.mjs';
import { OperationContext } from './operation-context.mjs';
import { assignTicket, openTicket, setTicketPriority } from './ticket-commands.mjs';
import { getTicket, listTickets } from './ticket-queries.mjs';
import { transitionTicket } from './ticket-transitions.mjs';

/** Operation name -> service `(context, args) => response`. */
export const SUPPORT_OPERATIONS = Object.freeze({
  'support.set_calendar': setCalendar,
  'support.add_holiday': addHoliday,
  'support.remove_holiday': removeHoliday,
  'support.set_sla_policy': setSlaPolicy,
  'support.get_calendar': getCalendar,
  'support.open_ticket': openTicket,
  'support.get_ticket': getTicket,
  'support.assign': assignTicket,
  'support.transition': transitionTicket,
  'support.set_priority': setTicketPriority,
  'support.comment': addComment,
  'support.list_comments': listComments,
  'support.escalate': escalateTicket,
  'support.run_escalations': runEscalations,
  'support.list_tickets': listTickets,
  'support.metrics': computeMetrics,
});

/**
 * Runs a service, converting documented refusals into `{ ok: false }`; any
 * other exception (an undocumented code included) propagates.
 * @param {string} operation
 * @param {() => OperationContext} contextFactory
 * @param {unknown} args
 * @returns {object}
 */
export function runSupportService(operation, contextFactory, args) {
  try {
    return SUPPORT_OPERATIONS[operation](contextFactory(), args);
  } catch (error) {
    if (isSupportError(error) && isDocumentedSupportError(operation, error.code)) {
      return toFailureResponse(error);
    }
    throw error;
  }
}

/**
 * Builds the protocol handlers.
 * @param {SupportStore} store
 * @param {() => void} markDirty
 * @returns {Record<string, (args: unknown, request: object) => object>}
 */
export function buildSupportHandlers(store, markDirty) {
  const handlers = {};
  for (const operation of Object.keys(SUPPORT_OPERATIONS)) {
    handlers[operation] = (args, request) =>
      runSupportService(operation, () => new OperationContext(store, markDirty, request), args);
  }
  return handlers;
}
