/**
 * `audit.append` (§6.1).
 */
import { splitAppendRequest } from '../domain/event-input.mjs';
import { appendResponse } from '../format/audit-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { APPEND_SCHEMA } from '../validation/schemas/append-schemas.mjs';
import { ensureClockNotBackwards, ensureRetainedCapacity, findDuplicateEvent } from './append-guards.mjs';
import { appendToChain } from './chain-writer.mjs';

/**
 * Appends one event, or returns the existing one for an idempotent replay (no other check).
 * @param {AuditStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function appendEventService(store, args, request) {
  const { org, input } = splitAppendRequest(parseAuditArguments(args, APPEND_SCHEMA));
  const current = store.read(org);
  const duplicate = findDuplicateEvent(current, input);
  if (duplicate !== undefined) {
    return appendResponse(true, duplicate);
  }
  ensureClockNotBackwards(current, request.at);
  ensureRetainedCapacity(current, 1);
  return appendResponse(false, appendToChain(store.write(org), input, { org, at: request.at }));
}
