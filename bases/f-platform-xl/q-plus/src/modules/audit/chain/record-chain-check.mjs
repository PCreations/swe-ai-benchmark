/**
 * Integrity check of a chain supplied by the caller (§6.8), without reading the state.
 */
import { computeEventHash } from './event-hash.mjs';

/**
 * @typedef {object} RecordCheckResult
 * @property {boolean} valid
 * @property {number} checked
 * @property {string|null} headHash
 * @property {{index: number, seq: number, reason: string}|null} failure
 */

/**
 * Failure reason of the link between a record and its predecessor, or null.
 * @param {AuditEvent} record
 * @param {AuditEvent} previous
 * @returns {string|null}
 */
export function linkFailure(record, previous) {
  if (record.seq !== previous.seq + 1) {
    return 'seq_gap';
  }
  if (record.at < previous.at) {
    return 'time_regression';
  }
  return record.prev_hash === previous.hash ? null : 'prev_hash_mismatch';
}

/**
 * Failure reason of the first record against the expected previous digest, or null.
 * @param {AuditEvent} record
 * @param {string|undefined} expectedPrevHash
 * @returns {string|null}
 */
export function firstRecordFailure(record, expectedPrevHash) {
  return expectedPrevHash !== undefined && record.prev_hash !== expectedPrevHash ? 'prev_hash_mismatch' : null;
}

/**
 * Failure reason of record `index`, or null.
 * @param {AuditEvent[]} records
 * @param {number} index
 * @param {{org: string, expectedPrevHash?: string}} context
 * @returns {string|null}
 */
export function recordFailureAt(records, index, context) {
  const record = records[index];
  const reason = index === 0
    ? firstRecordFailure(record, context.expectedPrevHash)
    : linkFailure(record, records[index - 1]);
  if (reason !== null) {
    return reason;
  }
  return computeEventHash(record, context.org) === record.hash ? null : 'hash_mismatch';
}

/**
 * Checks the records in order and stops at the first failure.
 * @param {AuditEvent[]} records at least one
 * @param {{org: string, expectedPrevHash?: string}} context
 * @returns {RecordCheckResult}
 */
export function checkRecordChain(records, context) {
  for (let index = 0; index < records.length; index += 1) {
    const reason = recordFailureAt(records, index, context);
    if (reason !== null) {
      return { valid: false, checked: index, headHash: null, failure: { index, seq: records[index].seq, reason } };
    }
  }
  return { valid: true, checked: records.length, headHash: records[records.length - 1].hash, failure: null };
}
