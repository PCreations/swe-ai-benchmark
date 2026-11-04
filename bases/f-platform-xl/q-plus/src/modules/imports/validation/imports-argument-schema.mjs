import { rejectMalformedWhen } from '../errors/imports-operation-error.mjs';
import { REJECTED_VALUE } from './imports-field-checks.mjs';

/**
 * Declarative argument validation of the imports operations (doc §2,
 * conventions of inventory §2.2): unknown field, missing required field,
 * wrong type, out of bounds or `null` all give INVALID_ARGUMENT.
 */

/**
 * @typedef {object} ImportsFieldRule
 * @property {(value: unknown) => unknown} check
 * @property {boolean} required
 * @property {unknown} [fallback] default value of an absent optional field
 */

/**
 * @param {(value: unknown) => unknown} check
 * @returns {ImportsFieldRule}
 */
export function mandatoryField(check) {
  return { check, required: true };
}

/**
 * @param {(value: unknown) => unknown} check
 * @param {unknown} [fallback] default applied when absent
 * @returns {ImportsFieldRule}
 */
export function optionalField(check, fallback) {
  return { check, required: false, fallback };
}

/**
 * True for a JSON object (not null, not an array).
 * @param {unknown} value
 * @returns {boolean}
 */
export function isPlainJsonObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * True when `value` is an object whose own keys are exactly `keys`.
 * @param {unknown} value
 * @param {readonly string[]} keys
 * @returns {boolean}
 */
export function hasExactKeys(value, keys) {
  if (!isPlainJsonObject(value)) {
    return false;
  }
  const own = Object.keys(value);
  return own.length === keys.length && keys.every((key) => Object.hasOwn(value, key));
}

/**
 * Validates `args` against field rules and returns the accepted values with
 * defaults applied (an optional field without default stays absent).
 * @param {unknown} args
 * @param {Record<string, ImportsFieldRule>} rules
 * @returns {Record<string, any>}
 */
export function checkImportsArguments(args, rules) {
  rejectMalformedWhen(!isPlainJsonObject(args));
  for (const name of Object.keys(args)) {
    rejectMalformedWhen(!Object.hasOwn(rules, name));
  }
  const values = {};
  for (const [name, rule] of Object.entries(rules)) {
    const accepted = acceptField(args, name, rule);
    if (accepted !== undefined) {
      values[name] = accepted;
    }
  }
  return values;
}

/**
 * @param {object} args
 * @param {string} name
 * @param {ImportsFieldRule} rule
 * @returns {unknown}
 */
function acceptField(args, name, rule) {
  if (!Object.hasOwn(args, name) || args[name] === undefined) {
    rejectMalformedWhen(rule.required);
    return rule.fallback;
  }
  rejectMalformedWhen(args[name] === null);
  const accepted = rule.check(args[name]);
  rejectMalformedWhen(accepted === REJECTED_VALUE);
  return accepted;
}
