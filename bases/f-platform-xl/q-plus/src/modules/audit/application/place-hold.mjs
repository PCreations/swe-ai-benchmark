/**
 * `audit.place_hold` (§6.11).
 */
import { auditAlreadyExists, auditResourceExhausted } from '../errors/audit-error.mjs';
import { MAX_HOLDS } from '../domain/audit-limits.mjs';
import { createLegalHold, holdCoversEvent } from '../domain/legal-hold.mjs';
import { placeHoldResponse } from '../format/governance-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { PLACE_HOLD_SCHEMA } from '../validation/schemas/governance-schemas.mjs';

/**
 * Checks 2 and 3.
 * @param {OrganizationLog} log
 * @param {string} holdId
 */
export function checkNewHold(log, holdId) {
  if (log.holds.has(holdId)) {
    throw auditAlreadyExists(`hold ${holdId}`);
  }
  if (log.holds.size >= MAX_HOLDS) {
    throw auditResourceExhausted('too many holds');
  }
}

/**
 * Number of retained events a hold covers.
 * @param {OrganizationLog} log
 * @param {LegalHold} hold
 * @returns {number}
 */
export function countCoveredEvents(log, hold) {
  return log.events.filter((event) => holdCoversEvent(hold, event)).length;
}

/**
 * Places a legal hold.
 * @param {AuditStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function placeHoldService(store, args, request) {
  const parsed = parseAuditArguments(args, PLACE_HOLD_SCHEMA);
  checkNewHold(store.read(parsed.org), parsed.hold_id);
  const log = store.write(parsed.org);
  const hold = createLegalHold(parsed, request.at);
  log.holds.set(hold.hold_id, hold);
  return placeHoldResponse(hold, countCoveredEvents(log, hold));
}
