/**
 * Error codes each operation may answer with (§11). The handler registry
 * checks every refusal against this table: a code outside it is a bug and is
 * raised instead of being sent to the caller.
 */

const ARG = 'INVALID_ARGUMENT';

/** Operation name -> documented error codes. */
export const SUPPORT_OPERATION_ERRORS = Object.freeze({
  'support.set_calendar': Object.freeze([ARG, 'CONFLICT', 'FAILED_PRECONDITION']),
  'support.add_holiday': Object.freeze([ARG, 'ALREADY_EXISTS', 'RESOURCE_EXHAUSTED']),
  'support.remove_holiday': Object.freeze([ARG, 'NOT_FOUND']),
  'support.set_sla_policy': Object.freeze([ARG]),
  'support.get_calendar': Object.freeze([ARG]),
  'support.open_ticket': Object.freeze([ARG, 'ALREADY_EXISTS', 'RESOURCE_EXHAUSTED']),
  'support.get_ticket': Object.freeze([ARG, 'NOT_FOUND']),
  'support.assign': Object.freeze([ARG, 'NOT_FOUND', 'FAILED_PRECONDITION', 'CONFLICT']),
  'support.transition': Object.freeze([ARG, 'NOT_FOUND', 'CONFLICT', 'FAILED_PRECONDITION']),
  'support.set_priority': Object.freeze([ARG, 'NOT_FOUND', 'FAILED_PRECONDITION', 'CONFLICT']),
  'support.comment': Object.freeze([ARG, 'NOT_FOUND', 'FAILED_PRECONDITION', 'RESOURCE_EXHAUSTED']),
  'support.list_comments': Object.freeze([ARG, 'NOT_FOUND']),
  'support.escalate': Object.freeze([ARG, 'NOT_FOUND', 'FAILED_PRECONDITION', 'RESOURCE_EXHAUSTED']),
  'support.run_escalations': Object.freeze([ARG]),
  'support.list_tickets': Object.freeze([ARG]),
  'support.metrics': Object.freeze([ARG, 'OUT_OF_RANGE']),
});

/**
 * True when the code is documented for the operation.
 * @param {string} operation
 * @param {string} code
 * @returns {boolean}
 */
export function isDocumentedSupportError(operation, code) {
  return (SUPPORT_OPERATION_ERRORS[operation] ?? []).includes(code);
}
