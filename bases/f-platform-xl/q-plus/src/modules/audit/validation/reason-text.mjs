/**
 * Normalisation of the only free text, `reason` (§2.4): well-formed, trim of SP/HT/LF/CR, NFC,
 * no control character, 0 to 140 code points.
 */
import { invalidAuditArgument } from '../errors/audit-error.mjs';
import { codePointLength, isWellFormedText } from './value-guards.mjs';

/** Leading or trailing run of the four trimmed characters. */
const REASON_EDGE_BLANKS = /^[ \u0009\u000A\u000D]+|[ \u0009\u000A\u000D]+$/g;

/** Refused characters. */
const REASON_CONTROL = /[\u0000-\u001F\u007F]/;

/** Longest reason, in code points. */
export const MAX_REASON_LENGTH = 140;

/**
 * Trims the four blank characters at both ends, and only those.
 * @param {string} text
 * @returns {string}
 */
export function trimReasonEdges(text) {
  return text.replace(REASON_EDGE_BLANKS, '');
}

/**
 * Normalised reason, or throws `INVALID_ARGUMENT`.
 * @param {unknown} value
 * @returns {string}
 */
export function reasonRule(value) {
  if (!isWellFormedText(value)) {
    throw invalidAuditArgument('reason must be a well-formed string');
  }
  const normalized = trimReasonEdges(value).normalize('NFC');
  if (REASON_CONTROL.test(normalized) || codePointLength(normalized) > MAX_REASON_LENGTH) {
    throw invalidAuditArgument('reason is malformed');
  }
  return normalized;
}
