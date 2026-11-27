import { isPlainObject, isIntegerBetween } from '../../validation/primitives.mjs';

/**
 * Helpers shared by the value types to read a raw `constraints` argument.
 * A reader answers `undefined` when the raw form is invalid, which the
 * type registry reports as `INVALID_ARGUMENT`.
 */

/** Marker returned by readers when the raw constraints are invalid. */
export const INVALID_CONSTRAINTS = undefined;

/**
 * Tells whether `raw` is an object whose fields all belong to `allowed`.
 * @param {unknown} raw
 * @param {readonly string[]} allowed
 * @returns {boolean}
 */
export function hasOnlyFields(raw, allowed) {
  return isPlainObject(raw) && Object.keys(raw).every((field) => allowed.includes(field));
}

/**
 * Reads an optional integer field within bounds.
 * @param {Record<string, unknown>} raw
 * @param {string} field
 * @param {{ min: number, max: number, fallback: number|null }} bounds
 * @returns {{ valid: boolean, value: number|null }}
 */
export function readOptionalInteger(raw, field, bounds) {
  if (!Object.hasOwn(raw, field)) return { valid: true, value: bounds.fallback };
  const value = raw[field];
  if (!isIntegerBetween(value, bounds.min, bounds.max)) return { valid: false, value: null };
  return { valid: true, value };
}

/**
 * Reads two optional integer bounds and checks `low ≤ high` when both are
 * set.
 * @param {Record<string, unknown>} raw
 * @param {[string, string]} fields names of the low and high fields
 * @param {{ min: number, max: number, lowFallback: number|null, highFallback: number|null }} bounds
 * @returns {[number|null, number|null]|undefined}
 */
export function readOrderedPair(raw, fields, bounds) {
  const low = readOptionalInteger(raw, fields[0], { ...bounds, fallback: bounds.lowFallback });
  const high = readOptionalInteger(raw, fields[1], { ...bounds, fallback: bounds.highFallback });
  if (!low.valid || !high.valid) return INVALID_CONSTRAINTS;
  if (low.value !== null && high.value !== null && low.value > high.value) return INVALID_CONSTRAINTS;
  return [low.value, high.value];
}
