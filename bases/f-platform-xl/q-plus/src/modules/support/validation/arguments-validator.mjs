/**
 * Generic validation of an operation's `args` (§2.2), always the first check
 * of an operation: object shape, unknown fields, required fields, field types
 * and formats, then cross-field constraints.
 */

import { rejectArgument } from '../shared/errors.mjs';
import { hasOwnField, isJsonObject, unknownKeysOf } from './json-shapes.mjs';

/**
 * @typedef {object} OperationSchema
 * @property {Record<string, FieldSpec>} fields
 * @property {Array<(values: Record<string, unknown>) => boolean>} [crossChecks]
 *   predicates that must all hold on the parsed values
 */

/**
 * Parses one field of `args` according to its specification.
 * @param {Record<string, unknown>} args
 * @param {string} name
 * @param {FieldSpec} spec
 * @returns {unknown}
 */
function parseOneField(args, name, spec) {
  if (!hasOwnField(args, name)) {
    if (spec.required) {
      rejectArgument(`missing field ${name}`);
    }
    return spec.fallback;
  }
  const raw = args[name];
  if (raw === null) {
    if (!spec.nullable) {
      rejectArgument(`null not permitted for ${name}`);
    }
    return null;
  }
  return spec.parse(raw);
}

/**
 * Validates and normalises `args`.
 * @param {unknown} args
 * @param {OperationSchema} schema
 * @returns {Record<string, unknown>} parsed values, defaults applied
 */
export function validateArguments(args, schema) {
  if (!isJsonObject(args)) {
    rejectArgument('args must be an object');
  }
  const names = Object.keys(schema.fields);
  if (unknownKeysOf(args, names).length > 0) {
    rejectArgument('unknown field');
  }
  const values = {};
  for (const name of names) {
    values[name] = parseOneField(args, name, schema.fields[name]);
  }
  for (const check of schema.crossChecks ?? []) {
    if (!check(values)) {
      rejectArgument('cross-field constraint');
    }
  }
  return values;
}
