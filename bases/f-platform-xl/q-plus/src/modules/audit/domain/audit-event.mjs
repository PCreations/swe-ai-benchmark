/**
 * Audit events (§3.1). The stored record holds exactly the eleven fields of the event view.
 */
import { computeEventHash } from '../chain/event-hash.mjs';
import { DEFAULT_SEVERITY } from './severity.mjs';

/**
 * @typedef {object} AuditEvent
 * @property {number} seq
 * @property {string} at
 * @property {string} actor
 * @property {string} action
 * @property {string} severity
 * @property {string} target_type
 * @property {string} target_id
 * @property {string|null} event_id
 * @property {Record<string, null|boolean|number|string>} data
 * @property {string} prev_hash
 * @property {string} hash
 */

/**
 * @typedef {object} EventInput
 * @property {string} actor
 * @property {string} action
 * @property {string} [severity]
 * @property {string} target_type
 * @property {string} target_id
 * @property {string} [event_id]
 * @property {Record<string, unknown>} [data]
 */

/**
 * Content of an input with its defaults applied (§4.3).
 * @param {EventInput} input
 * @returns {Omit<AuditEvent, 'seq'|'at'|'prev_hash'|'hash'>}
 */
export function eventContentOf(input) {
  return {
    actor: input.actor,
    action: input.action,
    severity: input.severity ?? DEFAULT_SEVERITY,
    target_type: input.target_type,
    target_id: input.target_id,
    event_id: input.event_id ?? null,
    data: { ...(input.data ?? {}) },
  };
}

/**
 * Builds a chained event and computes its digest.
 * @param {EventInput} input normalised input
 * @param {{seq: number, at: string, prevHash: string, org: string}} position
 * @returns {AuditEvent}
 */
export function buildChainedEvent(input, position) {
  const content = eventContentOf(input);
  const event = {
    seq: position.seq,
    at: position.at,
    actor: content.actor,
    action: content.action,
    severity: content.severity,
    target_type: content.target_type,
    target_id: content.target_id,
    event_id: content.event_id,
    data: content.data,
    prev_hash: position.prevHash,
    hash: '',
  };
  event.hash = computeEventHash(event, position.org);
  return event;
}
