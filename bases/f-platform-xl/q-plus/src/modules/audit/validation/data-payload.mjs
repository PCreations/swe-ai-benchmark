/**
 * Rules of the `data` payload (§2.3): a flat object of at most 20 keys whose values are null,
 * booleans, safe integers or strings of at most 200 code points. Strings are NFC-normalised for
 * stored events; `verify_chain` checks records without normalisation. The result has its keys
 * sorted by code points and `-0` replaced by `0`.
 */
import { invalidAuditArgument } from '../errors/audit-error.mjs';
import { compareByCodePoints } from '../domain/compare.mjs';
import { DATA_KEY_PATTERN } from './patterns.mjs';
import { codePointLength, isPlainRecord, isWellFormedText } from './value-guards.mjs';

/** Most keys in a payload. */
export const MAX_DATA_KEYS = 20;

/** Longest string value, in code points. */
export const MAX_DATA_STRING_LENGTH = 200;

/**
 * Normalises a string value (optionally to NFC) and checks its length.
 * @param {string} value
 * @param {boolean} applyNfc
 * @returns {string}
 */
export function dataStringValue(value, applyNfc) {
  if (!isWellFormedText(value)) {
    throw invalidAuditArgument('data string is not well formed');
  }
  const normalized = applyNfc ? value.normalize('NFC') : value;
  if (codePointLength(normalized) > MAX_DATA_STRING_LENGTH) {
    throw invalidAuditArgument('data string is too long');
  }
  return normalized;
}

/**
 * Validates one scalar value of the payload.
 * @param {unknown} value
 * @param {boolean} applyNfc
 * @returns {null|boolean|number|string}
 */
export function dataScalarValue(value, applyNfc) {
  if (value === null || typeof value === 'boolean') {
    return value;
  }
  if (typeof value === 'number' && Number.isSafeInteger(value)) {
    return value === 0 ? 0 : value;
  }
  if (typeof value === 'string') {
    return dataStringValue(value, applyNfc);
  }
  throw invalidAuditArgument('data value has an unsupported type');
}

/**
 * Validates the payload and returns its normalised copy, keys sorted.
 * @param {unknown} value
 * @param {boolean} applyNfc
 * @returns {Record<string, null|boolean|number|string>}
 */
export function normalizeDataPayload(value, applyNfc) {
  if (!isPlainRecord(value)) {
    throw invalidAuditArgument('data must be an object');
  }
  const keys = Object.keys(value);
  if (keys.length > MAX_DATA_KEYS || !keys.every((key) => DATA_KEY_PATTERN.test(key))) {
    throw invalidAuditArgument('data keys are malformed');
  }
  const entries = keys.sort(compareByCodePoints).map((key) => [key, dataScalarValue(value[key], applyNfc)]);
  return Object.fromEntries(entries);
}

/**
 * Rule of `data` for stored events (NFC applied).
 * @param {unknown} value
 * @returns {Record<string, unknown>}
 */
export function storedDataRule(value) {
  return normalizeDataPayload(value, true);
}

/**
 * Rule of `data` for records checked by `verify_chain` (hashed as received).
 * @param {unknown} value
 * @returns {Record<string, unknown>}
 */
export function receivedDataRule(value) {
  return normalizeDataPayload(value, false);
}
