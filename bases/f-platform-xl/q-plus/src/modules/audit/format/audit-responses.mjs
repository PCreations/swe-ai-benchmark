/**
 * Success responses of the audit operations, fields in documented order. Services compute,
 * these mappers shape.
 */
import { firstSeqOf, lastSeqOf } from '../domain/log-metrics.mjs';
import { toEventView, toEventViews } from './event-view.mjs';

/**
 * `append` (§6.1).
 * @param {boolean} duplicate
 * @param {AuditEvent} event
 * @returns {object}
 */
export function appendResponse(duplicate, event) {
  return { ok: true, duplicate, event: toEventView(event) };
}

/**
 * `append_batch` (§6.2).
 * @param {number} appended
 * @param {AuditEvent[]} events one per batch item
 * @returns {object}
 */
export function batchResponse(appended, events) {
  return { ok: true, appended, duplicates: events.length - appended, events: toEventViews(events) };
}

/**
 * `get` (§6.3).
 * @param {AuditEvent} event
 * @returns {object}
 */
export function getResponse(event) {
  return { ok: true, event: toEventView(event) };
}

/**
 * `query` (§6.4).
 * @param {{events: AuditEvent[], nextCursor: string|null}} page
 * @returns {object}
 */
export function queryResponse(page) {
  return { ok: true, events: toEventViews(page.events), next_cursor: page.nextCursor };
}

/**
 * `count` (§6.5).
 * @param {string} groupBy
 * @param {number} total
 * @param {{groups: Array<{key: string, count: number}>, other: number}} grouped
 * @returns {object}
 */
export function countResponse(groupBy, total, grouped) {
  return { ok: true, group_by: groupBy, total, groups: grouped.groups, other: grouped.other };
}

/**
 * `export` (§6.6).
 * @param {string} format
 * @param {AuditEvent[]} events
 * @param {string} content
 * @returns {object}
 */
export function exportResponse(format, events, content) {
  return {
    ok: true,
    format,
    count: events.length,
    first_seq: firstSeqOf(events),
    last_seq: lastSeqOf(events),
    content,
  };
}

/**
 * `verify` (§6.7).
 * @param {StoredCheckResult} result
 * @param {string} headHash
 * @returns {object}
 */
export function verifyResponse(result, headHash) {
  return {
    ok: true,
    valid: result.valid,
    checked: result.checked,
    first_seq: result.firstSeq,
    last_seq: result.lastSeq,
    head_hash: headHash,
    failure: result.failure,
  };
}

/**
 * `verify_chain` (§6.8).
 * @param {RecordCheckResult} result
 * @returns {object}
 */
export function verifyChainResponse(result) {
  return { ok: true, valid: result.valid, checked: result.checked, head_hash: result.headHash, failure: result.failure };
}
