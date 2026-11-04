import { rejectInvalidWhen } from '../errors/operation-error.mjs';
import { INVALID_FIELD } from './field-types.mjs';

/**
 * Declarative argument validation (doc §2.2).
 *
 * A schema maps each accepted field to a {@link FieldRule}. Validation
 * rejects unknown fields, missing required fields, `null` (unless the rule
 * allows it) and values refused by the field checker, then runs the
 * schema's cross-field `refine` predicates. Every refusal is
 * INVALID_ARGUMENT, so the order between fields is irrelevant.
 */

/**
 * @typedef {object} FieldRule
 * @property {(value: unknown) => unknown} check normalising checker
 * @property {boolean} [required]
 * @property {boolean} [nullable] `null` accepted and kept as `null`
 */

/**
 * @typedef {object} ArgumentSchema
 * @property {Record<string, FieldRule>} fields
 * @property {Array<(values: object) => boolean>} [refine] each must return true
 */

/**
 * Declares a required field.
 * @param {(value: unknown) => unknown} check
 * @returns {FieldRule}
 */
export function required(check) {
  return { check, required: true };
}

/**
 * Declares an optional field.
 * @param {(value: unknown) => unknown} check
 * @returns {FieldRule}
 */
export function optional(check) {
  return { check, required: false };
}

/**
 * Declares an optional field that also accepts `null`.
 * @param {(value: unknown) => unknown} check
 * @returns {FieldRule}
 */
export function optionalNullable(check) {
  return { check, required: false, nullable: true };
}

/**
 * True for a plain JSON object (not an array, not null).
 * @param {unknown} value
 * @returns {boolean}
 */
export function isJsonObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Validates and normalises `args` against `schema`. Absent optional fields
 * are absent from the result (defaults are applied by the services).
 * @param {unknown} args
 * @param {ArgumentSchema} schema
 * @returns {Record<string, any>} normalised values
 */
export function validateArguments(args, schema) {
  rejectInvalidWhen(!isJsonObject(args));
  rejectUnknownFields(args, schema.fields);
  const values = {};
  for (const [name, rule] of Object.entries(schema.fields)) {
    const normalized = normalizeField(args, name, rule);
    if (normalized !== undefined) {
      values[name] = normalized;
    }
  }
  for (const predicate of schema.refine ?? []) {
    rejectInvalidWhen(!predicate(values));
  }
  return values;
}

/**
 * @param {object} args
 * @param {Record<string, FieldRule>} fields
 */
function rejectUnknownFields(args, fields) {
  for (const name of Object.keys(args)) {
    rejectInvalidWhen(!Object.hasOwn(fields, name));
  }
}

/**
 * @param {object} args
 * @param {string} name
 * @param {FieldRule} rule
 * @returns {unknown} normalised value, or undefined when absent
 */
function normalizeField(args, name, rule) {
  if (!Object.hasOwn(args, name) || args[name] === undefined) {
    rejectInvalidWhen(rule.required);
    return undefined;
  }
  const raw = args[name];
  if (raw === null) {
    rejectInvalidWhen(!rule.nullable);
    return null;
  }
  const normalized = rule.check(raw);
  rejectInvalidWhen(normalized === INVALID_FIELD);
  return normalized;
}
