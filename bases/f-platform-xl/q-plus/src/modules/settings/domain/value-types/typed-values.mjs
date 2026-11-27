import { valueTypeNamed } from './type-registry.mjs';

/**
 * Facade over the type registry used by the domain and the use cases.
 */

/**
 * Normalises a raw `constraints` argument for a type; an absent argument
 * yields the defaults. Answers `undefined` when the form is invalid.
 * @param {string} type
 * @param {unknown} raw `undefined` when the argument was omitted
 * @returns {object|undefined}
 */
export function normalizeConstraintsFor(type, raw) {
  return valueTypeNamed(type).normalizeConstraints(raw === undefined ? {} : raw);
}

/**
 * Confronts a raw value to a type. Answers the normalised value, or
 * `undefined` when the value does not have the type.
 * @param {string} type
 * @param {unknown} raw
 * @returns {unknown}
 */
export function normalizeValueFor(type, raw) {
  return valueTypeNamed(type).normalizeValue(raw);
}

/**
 * Tells whether a normalised value respects normalised constraints.
 * @param {string} type
 * @param {unknown} value
 * @param {object} constraints
 * @returns {boolean}
 */
export function valueSatisfies(type, value, constraints) {
  return valueTypeNamed(type).satisfies(value, constraints);
}

/**
 * Normalises a raw value and checks it in one step.
 * @param {string} type
 * @param {unknown} raw
 * @param {object} constraints
 * @returns {{ matchesType: boolean, satisfies: boolean, value: unknown }}
 */
export function confrontValue(type, raw, constraints) {
  const value = normalizeValueFor(type, raw);
  if (value === undefined) return { matchesType: false, satisfies: false, value };
  return { matchesType: true, satisfies: valueSatisfies(type, value, constraints), value };
}
