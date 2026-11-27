/**
 * Event digest `H(e)` (§4.2): SHA-256 of the UTF-8 bytes of the canonical form of the eleven
 * hashed fields, in lowercase hexadecimal.
 */
import { createHash } from 'node:crypto';
import { canonicalize } from './canonical-json.mjs';

/** Digest used before the first event and as initial anchor: 64 zeros. */
export const ZERO_HASH = '0'.repeat(64);

/**
 * @typedef {object} HashedFields
 * @property {number} seq
 * @property {string} at
 * @property {string} actor
 * @property {string} action
 * @property {string} severity
 * @property {string} target_type
 * @property {string} target_id
 * @property {string|null} event_id
 * @property {Record<string, unknown>} data
 * @property {string} prev_hash
 */

/**
 * Object whose canonical form is hashed; `hash` never enters it, `org` always does.
 * @param {HashedFields} event
 * @param {string} org
 * @returns {object}
 */
export function hashedObjectOf(event, org) {
  return {
    action: event.action,
    actor: event.actor,
    at: event.at,
    data: event.data,
    event_id: event.event_id,
    org,
    prev_hash: event.prev_hash,
    seq: event.seq,
    severity: event.severity,
    target_id: event.target_id,
    target_type: event.target_type,
  };
}

/**
 * Canonical text of an event (useful for diagnostics and tests).
 * @param {HashedFields} event
 * @param {string} org
 * @returns {string}
 */
export function canonicalEventText(event, org) {
  return canonicalize(hashedObjectOf(event, org));
}

/**
 * SHA-256 hex digest of a text's UTF-8 bytes.
 * @param {string} text
 * @returns {string}
 */
export function sha256Hex(text) {
  return createHash('sha256').update(text, 'utf8').digest('hex');
}

/**
 * `H(e)`.
 * @param {HashedFields} event
 * @param {string} org
 * @returns {string}
 */
export function computeEventHash(event, org) {
  return sha256Hex(canonicalEventText(event, org));
}
