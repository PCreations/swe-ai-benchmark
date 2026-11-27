/**
 * Shape check of operation arguments (doc §2.2): `args` must be a JSON object, every key must be
 * declared, every required field present, every present field of the right type.
 *
 * The result only contains declared names: present fields with their normalised value, and
 * absent optional fields that have a default. An absent field without default is left out, so
 * services can tell "absent" from "null" with {@link hasArg}.
 */
import { ensureValidArgument } from '../shared/errors.mjs';

/**
 * @typedef {{ field: FieldType, required: boolean, hasDefault: boolean, defaultValue?: unknown }} FieldSpec
 * @typedef {Readonly<Record<string, FieldSpec>>} ArgSchema
 */

/** Declares a mandatory field. */
export function requiredArg(field) {
  return Object.freeze({ field, required: true, hasDefault: false });
}

/** Declares an optional field without default. */
export function optionalArg(field) {
  return Object.freeze({ field, required: false, hasDefault: false });
}

/** Declares an optional field whose absence means `defaultValue` (a primitive or an empty list). */
export function defaultedArg(field, defaultValue) {
  return Object.freeze({ field, required: false, hasDefault: true, defaultValue });
}

/** Freezes a schema description. */
export function argSchema(fields) {
  return Object.freeze({ ...fields });
}

/** Tells whether `args` is a JSON object (not an array, not `null`). */
export function isArgsObject(args) {
  return typeof args === 'object' && args !== null && !Array.isArray(args);
}

/** Tells whether a parsed argument object carries a field (absent ≠ null). */
export function hasArg(parsed, name) {
  return Object.hasOwn(parsed, name);
}

/** Copies a default so that list defaults are never shared between calls. */
function freshDefault(value) {
  return Array.isArray(value) ? [...value] : value;
}

/** Parses one declared field of `args` into `parsed`. */
function parseDeclaredField(parsed, args, name, spec) {
  if (!Object.hasOwn(args, name)) {
    ensureValidArgument(!spec.required);
    if (spec.hasDefault) {
      parsed[name] = freshDefault(spec.defaultValue);
    }
    return;
  }
  const result = spec.field.parse(args[name]);
  ensureValidArgument(result.ok);
  parsed[name] = result.value;
}

/**
 * Applies the shape check; throws INVALID_ARGUMENT on the first violation.
 * @param {unknown} args raw arguments of the request
 * @param {ArgSchema} schema
 * @returns {Record<string, any>} parsed and normalised arguments
 */
export function parseArgs(args, schema) {
  ensureValidArgument(isArgsObject(args));
  ensureValidArgument(Object.keys(args).every((name) => Object.hasOwn(schema, name)));
  const parsed = {};
  for (const [name, spec] of Object.entries(schema)) {
    parseDeclaredField(parsed, args, name, spec);
  }
  return parsed;
}

/** Cross-argument rule: at least one of the given fields is present. */
export function requireAnyArg(parsed, names) {
  ensureValidArgument(names.some((name) => hasArg(parsed, name)));
}
