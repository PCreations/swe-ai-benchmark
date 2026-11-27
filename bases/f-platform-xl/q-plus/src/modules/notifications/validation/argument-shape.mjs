import { invalidArgument } from '../errors/notification-error.mjs';
import { isRecord } from './value-checks.mjs';

/**
 * Generic shape check (§2.2), used for `args` and for sub-objects: an
 * object, no unknown field, every required field present, `null` refused
 * unless the field is declared nullable, every present value accepted by
 * its rule.
 *
 * @typedef {{ required: boolean, nullable: boolean, accepts: (value: unknown) => boolean }} ArgumentRule
 * @typedef {Readonly<Record<string, ArgumentRule>>} ArgumentShape
 */

/**
 * @param {(value: unknown) => boolean} accepts
 * @returns {ArgumentRule}
 */
export function mandatory(accepts) {
  return Object.freeze({ required: true, nullable: false, accepts });
}

/**
 * @param {(value: unknown) => boolean} accepts
 * @returns {ArgumentRule}
 */
export function optional(accepts) {
  return Object.freeze({ required: false, nullable: false, accepts });
}

/**
 * Optional field that also accepts an explicit `null`.
 * @param {(value: unknown) => boolean} accepts
 * @returns {ArgumentRule}
 */
export function optionalOrNull(accepts) {
  return Object.freeze({ required: false, nullable: true, accepts });
}

/**
 * @param {unknown} value
 * @param {ArgumentShape} shape
 * @returns {boolean}
 */
export function conformsTo(value, shape) {
  if (!isRecord(value)) return false;
  if (Object.keys(value).some((name) => !Object.hasOwn(shape, name))) return false;
  return Object.entries(shape).every(([name, rule]) => fieldConforms(value, name, rule));
}

/**
 * @param {Record<string, unknown>} record
 * @param {string} name
 * @param {ArgumentRule} rule
 * @returns {boolean}
 */
function fieldConforms(record, name, rule) {
  if (!Object.hasOwn(record, name)) return !rule.required;
  const value = record[name];
  if (value === null) return rule.nullable;
  return value !== undefined && rule.accepts(value);
}

/**
 * Throws `INVALID_ARGUMENT` unless `args` conforms to `shape`.
 * @param {unknown} args
 * @param {ArgumentShape} shape
 * @returns {Record<string, any>}
 */
export function requireShape(args, shape) {
  if (!conformsTo(args, shape)) throw invalidArgument('malformed arguments');
  return args;
}

/**
 * Predicate factory for a nested object field.
 * @param {ArgumentShape} shape
 * @returns {(value: unknown) => boolean}
 */
export function objectOf(shape) {
  return (value) => conformsTo(value, shape);
}
