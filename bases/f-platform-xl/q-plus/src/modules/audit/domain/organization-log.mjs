/**
 * State of the audit log of one organisation (§3.2). Retained events are kept by increasing
 * `seq` and are always `purgedThrough + 1 … lastSeq`; an index maps each retained `event_id` to
 * its event.
 */
import { ZERO_HASH } from '../chain/event-hash.mjs';

/**
 * @typedef {object} OrganizationLog
 * @property {AuditEvent[]} events retained events, by seq
 * @property {number} lastSeq
 * @property {string} headHash
 * @property {number} purgedThrough
 * @property {string} anchorHash
 * @property {number|null} retentionDays
 * @property {string|null} lastAt
 * @property {Map<string, LegalHold>} holds by hold id
 * @property {Map<string, AuditEvent>} eventIdIndex retained events by event id
 */

/**
 * An empty log.
 * @returns {OrganizationLog}
 */
export function createOrganizationLog() {
  return {
    events: [],
    lastSeq: 0,
    headHash: ZERO_HASH,
    purgedThrough: 0,
    anchorHash: ZERO_HASH,
    retentionDays: null,
    lastAt: null,
    holds: new Map(),
    eventIdIndex: new Map(),
  };
}

/**
 * Retained event of a given seq, or undefined when absent or purged.
 * @param {OrganizationLog} log
 * @param {number} seq
 * @returns {AuditEvent|undefined}
 */
export function retainedEventAt(log, seq) {
  return seq > log.purgedThrough ? log.events[seq - log.purgedThrough - 1] : undefined;
}

/**
 * Retained event carrying an idempotency key.
 * @param {OrganizationLog} log
 * @param {string|undefined} eventId
 * @returns {AuditEvent|undefined}
 */
export function retainedEventWithId(log, eventId) {
  return eventId === undefined ? undefined : log.eventIdIndex.get(eventId);
}

/**
 * Appends a chained event and moves the head (§6.1 effect).
 * @param {OrganizationLog} log mutated
 * @param {AuditEvent} event
 */
export function pushChainedEvent(log, event) {
  log.events.push(event);
  log.lastSeq = event.seq;
  log.headHash = event.hash;
  log.lastAt = event.at;
  if (event.event_id !== null) {
    log.eventIdIndex.set(event.event_id, event);
  }
}

/**
 * Removes the first `count` retained events and moves the anchor (§6.10 effect).
 * @param {OrganizationLog} log mutated
 * @param {number} count
 */
export function dropRetainedPrefix(log, count) {
  if (count === 0) {
    return;
  }
  const removed = log.events.splice(0, count);
  for (const event of removed.filter((candidate) => candidate.event_id !== null)) {
    log.eventIdIndex.delete(event.event_id);
  }
  const last = removed[removed.length - 1];
  log.purgedThrough = last.seq;
  log.anchorHash = last.hash;
}

/**
 * Rebuilds the event id index from the retained events.
 * @param {OrganizationLog} log mutated
 */
export function reindexEventIds(log) {
  log.eventIdIndex = new Map(
    log.events.filter((event) => event.event_id !== null).map((event) => [event.event_id, event]),
  );
}
