import { invalidArgument } from '../errors/settings-error.mjs';
import { isPlainObject } from './primitives.mjs';

/**
 * Generic shape check (§2.2), the first control of every operation:
 * `args` is an object, no unknown field, every required field present,
 * `null` accepted nowhere, every present field accepted by its rule.
 *
 * @typedef {Readonly<Record<string, FieldRule>>} ArgumentSchema
 */

/**
 * Throws `INVALID_ARGUMENT` when `args` does not match `schema`.
 * @param {unknown} args
 * @param {ArgumentSchema} schema
 * @returns {Record<string, unknown>} the same arguments, typed as an object
 */
export function assertShape(args, schema) {
  if (!isPlainObject(args)) throw invalidArgument('args must be an object');
  assertNoUnknownField(args, schema);
  for (const [name, rule] of Object.entries(schema)) {
    assertField(args, name, rule);
  }
  return args;
}

/**
 * @param {Record<string, unknown>} args
 * @param {ArgumentSchema} schema
 */
function assertNoUnknownField(args, schema) {
  const unknown = Object.keys(args).find((name) => !Object.hasOwn(schema, name));
  if (unknown !== undefined) throw invalidArgument(`unknown field ${unknown}`);
}

/**
 * @param {Record<string, unknown>} args
 * @param {string} name
 * @param {FieldRule} rule
 */
function assertField(args, name, rule) {
  if (!Object.hasOwn(args, name)) {
    if (rule.required) throw invalidArgument(`missing field ${name}`);
    return;
  }
  const value = args[name];
  if (value === null || value === undefined) throw invalidArgument(`null field ${name}`);
  if (!rule.accepts(value)) throw invalidArgument(`malformed field ${name}`);
}
