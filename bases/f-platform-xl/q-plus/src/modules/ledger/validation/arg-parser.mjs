/**
 * Generic argument parser implementing the shape check of §2.1:
 * `args` is an object, required fields are present, unknown fields are refused, optional fields
 * are not `null`, every value passes its rule. Defaults are applied to absent optional fields and
 * the schema may add cross-field shape rules (`refine`).
 */
import { invalidArgument } from '../errors/ledger-error.mjs';
import { hasOwnField, isPlainObject } from './value-guards.mjs';

/**
 * @typedef {object} ArgumentSchema
 * @property {Record<string, FieldRule>} required
 * @property {Record<string, FieldRule>} [optional]
 * @property {Record<string, unknown>} [defaults] values for absent optional fields
 * @property {(parsed: Record<string, unknown>, raw: Record<string, unknown>) => void} [refine]
 */

/**
 * @param {unknown} args
 * @returns {Record<string, unknown>}
 */
function requireObject(args) {
  if (!isPlainObject(args)) {
    throw invalidArgument('arguments must be an object');
  }
  return args;
}

/**
 * @param {Record<string, unknown>} args
 * @param {ArgumentSchema} schema
 */
function rejectUnknownFields(args, schema) {
  const optional = schema.optional ?? {};
  for (const key of Object.keys(args)) {
    if (!hasOwnField(schema.required, key) && !hasOwnField(optional, key)) {
      throw invalidArgument(`unknown field ${key}`);
    }
  }
}

/**
 * @param {Record<string, unknown>} args
 * @param {ArgumentSchema} schema
 * @param {Record<string, unknown>} parsed
 */
function parseRequiredFields(args, schema, parsed) {
  for (const [key, rule] of Object.entries(schema.required)) {
    if (!hasOwnField(args, key)) {
      throw invalidArgument(`missing field ${key}`);
    }
    parsed[key] = rule(args[key]);
  }
}

/**
 * @param {Record<string, unknown>} args
 * @param {ArgumentSchema} schema
 * @param {Record<string, unknown>} parsed
 */
function parseOptionalFields(args, schema, parsed) {
  const defaults = schema.defaults ?? {};
  for (const [key, rule] of Object.entries(schema.optional ?? {})) {
    if (hasOwnField(args, key)) {
      if (args[key] === null) {
        throw invalidArgument(`field ${key} must not be null`);
      }
      parsed[key] = rule(args[key]);
    } else if (hasOwnField(defaults, key)) {
      parsed[key] = defaults[key];
    }
  }
}

/**
 * Parses and normalises operation arguments, or throws `INVALID_ARGUMENT`.
 * @param {unknown} args raw request arguments
 * @param {ArgumentSchema} schema
 * @returns {Record<string, any>} normalised arguments with defaults applied
 */
export function parseArguments(args, schema) {
  const raw = requireObject(args);
  rejectUnknownFields(raw, schema);
  const parsed = {};
  parseRequiredFields(raw, schema, parsed);
  parseOptionalFields(raw, schema, parsed);
  if (schema.refine !== undefined) {
    schema.refine(parsed, raw);
  }
  return parsed;
}

/**
 * Shape refinement: at least one of the listed optional fields must be present.
 * @param {readonly string[]} fields
 * @returns {(parsed: Record<string, unknown>, raw: Record<string, unknown>) => void}
 */
export function requireAnyOf(fields) {
  return (_parsed, raw) => {
    if (!fields.some((field) => hasOwnField(raw, field))) {
      throw invalidArgument(`one of ${fields.join(', ')} is required`);
    }
  };
}
