import { toNfc } from '../../shared/unicode-text.mjs';
import { isEnumValue, hasDuplicates } from '../../validation/primitives.mjs';
import { hasOnlyFields, INVALID_CONSTRAINTS } from './constraint-reader.mjs';

/**
 * `enum` setting type: the value must be one of the declared `values`
 * (exact, case sensitive comparison). `values` is required and kept in the
 * order received.
 */

const ENUM_CONSTRAINT_FIELDS = Object.freeze(['values']);

/** Largest number of allowed values of an enumeration. */
const MAX_ENUM_VALUES = 50;

/**
 * @param {unknown} values
 * @returns {boolean}
 */
function isEnumValueList(values) {
  if (!Array.isArray(values)) return false;
  if (values.length < 1 || values.length > MAX_ENUM_VALUES) return false;
  return values.every(isEnumValue) && !hasDuplicates(values);
}

/**
 * @param {unknown} raw
 * @returns {{ values: string[] }|undefined}
 */
function normalizeEnumConstraints(raw) {
  if (!hasOnlyFields(raw, ENUM_CONSTRAINT_FIELDS)) return INVALID_CONSTRAINTS;
  if (!isEnumValueList(raw.values)) return INVALID_CONSTRAINTS;
  return { values: [...raw.values] };
}

/**
 * @param {unknown} raw
 * @returns {string|undefined}
 */
function normalizeEnumValue(raw) {
  return typeof raw === 'string' ? toNfc(raw) : undefined;
}

/**
 * @param {string} value
 * @param {{ values: readonly string[] }} constraints
 * @returns {boolean}
 */
function enumSatisfies(value, constraints) {
  return constraints.values.includes(value);
}

/** Descriptor of the `enum` type. */
export const ENUM_TYPE = Object.freeze({
  name: 'enum',
  normalizeConstraints: normalizeEnumConstraints,
  normalizeValue: normalizeEnumValue,
  satisfies: enumSatisfies,
});
