import { toNfc, codePointCount } from '../../shared/unicode-text.mjs';
import { MAX_STRING_VALUE_LENGTH } from '../../validation/bounds.mjs';
import { hasOnlyFields, readOrderedPair, INVALID_CONSTRAINTS } from './constraint-reader.mjs';

/**
 * `string` setting type: length bounds in code points, value stored in NFC.
 */

const STRING_CONSTRAINT_FIELDS = Object.freeze(['min_len', 'max_len']);

const LENGTH_BOUNDS = Object.freeze({
  min: 0,
  max: MAX_STRING_VALUE_LENGTH,
  lowFallback: 0,
  highFallback: 256,
});

/**
 * @param {unknown} raw
 * @returns {{ min_len: number, max_len: number }|undefined}
 */
function normalizeStringConstraints(raw) {
  if (!hasOnlyFields(raw, STRING_CONSTRAINT_FIELDS)) return INVALID_CONSTRAINTS;
  const pair = readOrderedPair(raw, ['min_len', 'max_len'], LENGTH_BOUNDS);
  if (pair === INVALID_CONSTRAINTS) return INVALID_CONSTRAINTS;
  return { min_len: pair[0], max_len: pair[1] };
}

/**
 * @param {unknown} raw
 * @returns {string|undefined}
 */
function normalizeStringValue(raw) {
  return typeof raw === 'string' ? toNfc(raw) : undefined;
}

/**
 * @param {string} value
 * @param {{ min_len: number, max_len: number }} constraints
 * @returns {boolean}
 */
function stringSatisfies(value, constraints) {
  const length = codePointCount(value);
  return length >= constraints.min_len && length <= constraints.max_len;
}

/** Descriptor of the `string` type. */
export const STRING_TYPE = Object.freeze({
  name: 'string',
  normalizeConstraints: normalizeStringConstraints,
  normalizeValue: normalizeStringValue,
  satisfies: stringSatisfies,
});
