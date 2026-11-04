/**
 * `audit.get` (§6.3).
 */
import { auditFailedPrecondition, auditNotFound } from '../errors/audit-error.mjs';
import { retainedEventAt } from '../domain/organization-log.mjs';
import { getResponse } from '../format/audit-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { GET_EVENT_SCHEMA } from '../validation/schemas/read-schemas.mjs';

/**
 * Checks 2 and 3: the seq was assigned and is still retained.
 * @param {OrganizationLog} log
 * @param {number} seq
 */
export function ensureSeqRetained(log, seq) {
  if (seq > log.lastSeq) {
    throw auditNotFound(`seq ${seq} was never assigned`);
  }
  if (seq <= log.purgedThrough) {
    throw auditFailedPrecondition(`seq ${seq} was purged`);
  }
}

/**
 * Reads one retained event by seq.
 * @param {AuditStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function getEventService(store, args) {
  const { org, seq } = parseAuditArguments(args, GET_EVENT_SCHEMA);
  const log = store.read(org);
  ensureSeqRetained(log, seq);
  return getResponse(retainedEventAt(log, seq));
}
