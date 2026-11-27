/**
 * Integrity check of the stored chain (§6.7). Events outside the seq range only move the
 * « previous » link; events inside are checked for gaps, link mismatch and digest mismatch, and
 * the walk stops at the first failure.
 */
import { anchorLinkOf, linkOfEvent } from './chain-link.mjs';
import { computeEventHash } from './event-hash.mjs';

/**
 * @typedef {object} StoredCheckResult
 * @property {boolean} valid
 * @property {number} checked
 * @property {number|null} firstSeq
 * @property {number|null} lastSeq
 * @property {{seq: number, reason: string}|null} failure
 */

/**
 * Failure reason of one event against the previous link, or null.
 * @param {AuditEvent} event
 * @param {ChainLink} previous
 * @param {string} org
 * @returns {string|null}
 */
export function storedEventFailure(event, previous, org) {
  if (event.seq !== previous.seq + 1) {
    return 'seq_gap';
  }
  if (event.prev_hash !== previous.hash) {
    return 'prev_hash_mismatch';
  }
  return computeEventHash(event, org) === event.hash ? null : 'hash_mismatch';
}

/**
 * Records one successfully checked event.
 * @param {StoredCheckResult} result mutated
 * @param {number} seq
 */
function recordCheckedSeq(result, seq) {
  result.checked += 1;
  result.firstSeq ??= seq;
  result.lastSeq = seq;
}

/**
 * Walks the retained events of a log within `[fromSeq, toSeq]`.
 * @param {OrganizationLog} log
 * @param {{org: string, fromSeq: number, toSeq: number}} range
 * @returns {StoredCheckResult}
 */
export function checkStoredChain(log, range) {
  const result = { valid: true, checked: 0, firstSeq: null, lastSeq: null, failure: null };
  let previous = anchorLinkOf(log);
  for (const event of log.events) {
    if (event.seq >= range.fromSeq && event.seq <= range.toSeq) {
      const reason = storedEventFailure(event, previous, range.org);
      if (reason !== null) {
        return { ...result, valid: false, failure: { seq: event.seq, reason } };
      }
      recordCheckedSeq(result, event.seq);
    }
    previous = linkOfEvent(event);
  }
  return result;
}
