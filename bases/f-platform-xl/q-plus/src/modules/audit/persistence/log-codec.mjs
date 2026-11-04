/**
 * Snapshot of the audit state (§8). Each organisation log is written with its retained events,
 * counters, retention and holds; the event id index is rebuilt on load. Digests are never
 * recomputed: they only depend on stored values.
 */
import { toEventView } from '../format/event-view.mjs';
import { AuditStore } from '../domain/audit-store.mjs';
import { toHoldView } from '../domain/legal-hold.mjs';
import { createOrganizationLog, reindexEventIds } from '../domain/organization-log.mjs';

/** Version of the snapshot layout. */
export const AUDIT_SNAPSHOT_VERSION = 1;

/**
 * @param {string} org
 * @param {OrganizationLog} log
 * @returns {object}
 */
export function encodeOrganizationLog(org, log) {
  return {
    org,
    last_seq: log.lastSeq,
    head_hash: log.headHash,
    purged_through: log.purgedThrough,
    anchor_hash: log.anchorHash,
    retention_days: log.retentionDays,
    last_at: log.lastAt,
    events: log.events.map((event) => toEventView(event)),
    holds: [...log.holds.values()].map((hold) => toHoldView(hold)),
  };
}

/**
 * @param {any} json
 * @returns {OrganizationLog}
 */
export function decodeOrganizationLog(json) {
  const log = createOrganizationLog();
  log.lastSeq = json.last_seq;
  log.headHash = json.head_hash;
  log.purgedThrough = json.purged_through;
  log.anchorHash = json.anchor_hash;
  log.retentionDays = json.retention_days;
  log.lastAt = json.last_at;
  log.events = json.events.map((event) => toEventView(event));
  log.holds = new Map(json.holds.map((hold) => [hold.hold_id, toHoldView(hold)]));
  reindexEventIds(log);
  return log;
}

/**
 * JSON-serialisable snapshot of the store.
 * @param {AuditStore} store
 * @returns {object}
 */
export function encodeAuditStore(store) {
  return {
    version: AUDIT_SNAPSHOT_VERSION,
    organizations: store.organizations().map((org) => encodeOrganizationLog(org, store.logs.get(org))),
  };
}

/**
 * Store rebuilt from a snapshot; `undefined` gives an empty store.
 * @param {any} snapshot
 * @returns {AuditStore}
 */
export function decodeAuditStore(snapshot) {
  const store = new AuditStore();
  for (const json of snapshot?.organizations ?? []) {
    store.logs.set(json.org, decodeOrganizationLog(json));
  }
  return store;
}
