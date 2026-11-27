/**
 * `audit.append_batch` (§6.2): atomic append of the non-duplicate items, all with the same `at`.
 */
import { splitBatchRequest } from '../domain/event-input.mjs';
import { batchResponse } from '../format/audit-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { APPEND_BATCH_SCHEMA } from '../validation/schemas/append-schemas.mjs';
import { ensureClockNotBackwards, ensureRetainedCapacity, findDuplicateEvent } from './append-guards.mjs';
import { appendToChain } from './chain-writer.mjs';

/**
 * Classifies each item in order: the existing event for a duplicate, `undefined` for a new item.
 * A conflicting item makes the whole batch fail.
 * @param {OrganizationLog} log
 * @param {EventInput[]} inputs
 * @returns {Array<AuditEvent|undefined>}
 */
export function classifyBatchItems(log, inputs) {
  return inputs.map((input) => findDuplicateEvent(log, input));
}

/**
 * Checks 3 and 4: the clock only matters when the batch adds at least one event.
 * @param {OrganizationLog} log
 * @param {number} newCount
 * @param {string} at
 */
export function checkBatchAdmission(log, newCount, at) {
  if (newCount > 0) {
    ensureClockNotBackwards(log, at);
  }
  ensureRetainedCapacity(log, newCount);
}

/**
 * Appends a batch of events.
 * @param {AuditStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function appendBatchService(store, args, request) {
  const { org, inputs } = splitBatchRequest(parseAuditArguments(args, APPEND_BATCH_SCHEMA));
  const current = store.read(org);
  const existing = classifyBatchItems(current, inputs);
  const newCount = existing.filter((event) => event === undefined).length;
  checkBatchAdmission(current, newCount, request.at);
  const log = newCount > 0 ? store.write(org) : current;
  const events = inputs.map((input, index) => existing[index] ?? appendToChain(log, input, { org, at: request.at }));
  return batchResponse(newCount, events);
}
