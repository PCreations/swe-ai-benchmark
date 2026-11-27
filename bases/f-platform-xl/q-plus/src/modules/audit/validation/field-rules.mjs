/**
 * Field rules of the audit module. A rule `(value) => normalised` throws `INVALID_ARGUMENT` when the
 * value has the wrong type, format or bounds.
 */
import { invalidAuditArgument } from '../errors/audit-error.mjs';
import { SEVERITIES } from '../domain/severity.mjs';
import { isValidInstant } from './instant.mjs';
import {
  ACTOR_PATTERN, AUDIT_ORG_PATTERN, EVENT_ID_PATTERN, HASH_PATTERN, HOLD_ID_PATTERN,
  TARGET_ID_PATTERN, TARGET_TYPE_PATTERN, fitsPattern, isActionName,
} from './patterns.mjs';
import { isWholeNumberBetween } from './value-guards.mjs';

/** @typedef {(value: unknown) => unknown} AuditFieldRule */

/** Largest sequence number. */
export const MAX_SEQ = 1_000_000_000;

/**
 * Rule built from a predicate; the value is returned unchanged.
 * @param {(value: unknown) => boolean} accepts
 * @param {string} label
 * @returns {AuditFieldRule}
 */
export function predicateRule(accepts, label) {
  return (value) => {
    if (!accepts(value)) {
      throw invalidAuditArgument(`${label} is malformed`);
    }
    return value;
  };
}

/**
 * @param {RegExp} pattern
 * @param {string} label
 * @returns {AuditFieldRule}
 */
export function regexRule(pattern, label) {
  return predicateRule((value) => fitsPattern(value, pattern), label);
}

/**
 * @param {readonly string[]} allowed
 * @param {string} label
 * @returns {AuditFieldRule}
 */
export function choiceRule(allowed, label) {
  return predicateRule((value) => typeof value === 'string' && allowed.includes(value), label);
}

/**
 * @param {number} min
 * @param {number} max
 * @param {string} label
 * @returns {AuditFieldRule}
 */
export function wholeNumberRule(min, max, label) {
  return predicateRule((value) => isWholeNumberBetween(value, min, max), label);
}

/**
 * Accepts `null` or what the inner rule accepts.
 * @param {AuditFieldRule} inner
 * @returns {AuditFieldRule}
 */
export function nullableRule(inner) {
  return (value) => (value === null ? null : inner(value));
}

/** Organisation. */
export const auditOrgRule = regexRule(AUDIT_ORG_PATTERN, 'org');

/** Actor. */
export const actorRule = regexRule(ACTOR_PATTERN, 'actor');

/** Action (segments, at most 64 characters). */
export const actionRule = predicateRule(isActionName, 'action');

/** Target type. */
export const targetTypeRule = regexRule(TARGET_TYPE_PATTERN, 'target_type');

/** Target identifier. */
export const targetIdRule = regexRule(TARGET_ID_PATTERN, 'target_id');

/** Event identifier. */
export const eventIdRule = regexRule(EVENT_ID_PATTERN, 'event_id');

/** Hold identifier. */
export const holdIdRule = regexRule(HOLD_ID_PATTERN, 'hold_id');

/** Severity. */
export const severityRule = choiceRule(SEVERITIES, 'severity');

/** Instant. */
export const instantRule = predicateRule(isValidInstant, 'instant');

/** Hash digest. */
export const hashRule = regexRule(HASH_PATTERN, 'hash');

/** Sequence number. */
export const seqRule = wholeNumberRule(1, MAX_SEQ, 'seq');
