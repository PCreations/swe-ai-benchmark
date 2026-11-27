/**
 * Generic argument validation (§2.2), always the first check: object shape,
 * unknown fields, required fields, types and bounds, cross constraints.
 */

import { invalidArgument } from '../shared/staff-errors.mjs';
import { isPlainJsonObject, ownsKey } from './value-shapes.mjs';

/**
 * @typedef {object} ArgumentSchema
 * @property {Record<string, ArgumentField>} fields
 * @property {Array<(values: Record<string, unknown>) => boolean>} [constraints]
 */

/**
 * Parses one field.
 * @param {Record<string, unknown>} args
 * @param {string} name
 * @param {ArgumentField} field
 * @returns {unknown}
 */
function readField(args, name, field) {
  if (!ownsKey(args, name)) {
    if (field.required) {
      invalidArgument(`missing ${name}`);
    }
    return field.fallback;
  }
  if (args[name] === null) {
    if (!field.nullable) {
      invalidArgument(`null ${name}`);
    }
    return null;
  }
  return field.parse(args[name]);
}

/**
 * Validates `args` against a schema and returns the parsed values, absent
 * optional fields taking their default (`undefined` when "not supplied").
 * @param {unknown} args
 * @param {ArgumentSchema} schema
 * @returns {Record<string, unknown>}
 */
export function checkArguments(args, schema) {
  if (!isPlainJsonObject(args)) {
    invalidArgument('args must be an object');
  }
  const names = Object.keys(schema.fields);
  if (Object.keys(args).some((key) => !names.includes(key))) {
    invalidArgument('unknown field');
  }
  const values = {};
  for (const name of names) {
    values[name] = readField(args, name, schema.fields[name]);
  }
  if ((schema.constraints ?? []).some((holds) => !holds(values))) {
    invalidArgument('cross-field constraint');
  }
  return values;
}

/**
 * Cross constraint: at least one of the named fields was supplied.
 * @param {string[]} names
 * @returns {(values: Record<string, unknown>) => boolean}
 */
export function atLeastOneOf(names) {
  return (values) => names.some((name) => values[name] !== undefined);
}
