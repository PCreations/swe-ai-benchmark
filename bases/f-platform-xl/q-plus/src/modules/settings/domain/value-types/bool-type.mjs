import { hasOnlyFields, INVALID_CONSTRAINTS } from './constraint-reader.mjs';

/**
 * `bool` setting type: no constraint, any boolean is valid.
 */

/**
 * @param {unknown} raw
 * @returns {{}|undefined}
 */
function normalizeBoolConstraints(raw) {
  return hasOnlyFields(raw, []) ? {} : INVALID_CONSTRAINTS;
}

/**
 * @param {unknown} raw
 * @returns {boolean|undefined}
 */
function normalizeBoolValue(raw) {
  return typeof raw === 'boolean' ? raw : undefined;
}

/**
 * Booleans always satisfy their (empty) constraints.
 * @returns {boolean}
 */
function boolSatisfies() {
  return true;
}

/** Descriptor of the `bool` type. */
export const BOOL_TYPE = Object.freeze({
  name: 'bool',
  normalizeConstraints: normalizeBoolConstraints,
  normalizeValue: normalizeBoolValue,
  satisfies: boolSatisfies,
});
