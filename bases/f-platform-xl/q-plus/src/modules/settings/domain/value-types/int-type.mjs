import { isSafeInteger } from '../../validation/primitives.mjs';
import { hasOnlyFields, readOrderedPair, INVALID_CONSTRAINTS } from './constraint-reader.mjs';

/**
 * `int` setting type: optional inclusive bounds `min` and `max`.
 * A missing bound is written `null` in the normalised form.
 */

const INT_CONSTRAINT_FIELDS = Object.freeze(['min', 'max']);

const SAFE_BOUNDS = Object.freeze({
  min: -Number.MAX_SAFE_INTEGER,
  max: Number.MAX_SAFE_INTEGER,
  lowFallback: null,
  highFallback: null,
});

/**
 * @param {unknown} raw
 * @returns {{ min: number|null, max: number|null }|undefined}
 */
function normalizeIntConstraints(raw) {
  if (!hasOnlyFields(raw, INT_CONSTRAINT_FIELDS)) return INVALID_CONSTRAINTS;
  const pair = readOrderedPair(raw, ['min', 'max'], SAFE_BOUNDS);
  if (pair === INVALID_CONSTRAINTS) return INVALID_CONSTRAINTS;
  return { min: pair[0], max: pair[1] };
}

/**
 * @param {unknown} raw
 * @returns {number|undefined}
 */
function normalizeIntValue(raw) {
  return isSafeInteger(raw) ? raw : undefined;
}

/**
 * @param {number} value
 * @param {{ min: number|null, max: number|null }} constraints
 * @returns {boolean}
 */
function intSatisfies(value, constraints) {
  const aboveMin = constraints.min === null || value >= constraints.min;
  const belowMax = constraints.max === null || value <= constraints.max;
  return aboveMin && belowMax;
}

/** Descriptor of the `int` type. */
export const INT_TYPE = Object.freeze({
  name: 'int',
  normalizeConstraints: normalizeIntConstraints,
  normalizeValue: normalizeIntValue,
  satisfies: intSatisfies,
});
