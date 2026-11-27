/**
 * Checks shared by `append` and `append_batch`.
 */
import { auditConflict, auditFailedPrecondition, auditResourceExhausted } from '../errors/audit-error.mjs';
import { MAX_RETAINED_EVENTS } from '../domain/audit-limits.mjs';
import { hasSameContent } from '../domain/event-content.mjs';
import { retainedEventWithId } from '../domain/organization-log.mjs';

/**
 * Idempotency (§6.1-2): the retained event with the same key and content, `undefined` when the key
 * is new or absent; `CONFLICT` when the content differs.
 * @param {OrganizationLog} log
 * @param {EventInput} input
 * @returns {AuditEvent|undefined}
 */
export function findDuplicateEvent(log, input) {
  const existing = retainedEventWithId(log, input.event_id);
  if (existing !== undefined && !hasSameContent(existing, input)) {
    throw auditConflict(`event_id ${input.event_id} carries another content`);
  }
  return existing;
}

/**
 * `FAILED_PRECONDITION` when the clock goes backwards.
 * @param {OrganizationLog} log
 * @param {string} at
 */
export function ensureClockNotBackwards(log, at) {
  if (log.lastAt !== null && at < log.lastAt) {
    throw auditFailedPrecondition('request instant is before the last event');
  }
}

/**
 * `RESOURCE_EXHAUSTED` when adding events would exceed the retained capacity.
 * @param {OrganizationLog} log
 * @param {number} additional
 */
export function ensureRetainedCapacity(log, additional) {
  if (log.events.length + additional > MAX_RETAINED_EVENTS) {
    throw auditResourceExhausted('too many retained events');
  }
}
