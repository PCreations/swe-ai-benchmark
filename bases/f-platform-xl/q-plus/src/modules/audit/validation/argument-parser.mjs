/**
 * Shape check of §2.1: arguments are an object, required fields present, unknown fields refused,
 * optional fields not `null` (unless the schema allows it), values pass their rules. Defaults are
 * applied to absent optional fields; `refine` adds cross-field shape rules.
 */
import { invalidAuditArgument } from '../errors/audit-error.mjs';
import { isPlainRecord, ownsField } from './value-guards.mjs';

/**
 * @typedef {object} AuditSchema
 * @property {Record<string, AuditFieldRule>} required
 * @property {Record<string, AuditFieldRule>} [optional]
 * @property {Record<string, unknown>} [defaults]
 * @property {(parsed: Record<string, any>) => void} [refine]
 */

/**
 * @param {Record<string, unknown>} args
 * @param {AuditSchema} schema
 */
function refuseUnknownFields(args, schema) {
  const optional = schema.optional ?? {};
  const unknown = Object.keys(args).find((key) => !ownsField(schema.required, key) && !ownsField(optional, key));
  if (unknown !== undefined) {
    throw invalidAuditArgument(`unknown field ${unknown}`);
  }
}

/**
 * @param {Record<string, unknown>} args
 * @param {AuditSchema} schema
 * @param {Record<string, unknown>} parsed
 */
function readRequiredFields(args, schema, parsed) {
  for (const [key, rule] of Object.entries(schema.required)) {
    if (!ownsField(args, key)) {
      throw invalidAuditArgument(`missing field ${key}`);
    }
    parsed[key] = rule(args[key]);
  }
}

/**
 * @param {Record<string, unknown>} args
 * @param {AuditSchema} schema
 * @param {Record<string, unknown>} parsed
 */
function readOptionalFields(args, schema, parsed) {
  const defaults = schema.defaults ?? {};
  for (const [key, rule] of Object.entries(schema.optional ?? {})) {
    if (!ownsField(args, key)) {
      if (ownsField(defaults, key)) {
        parsed[key] = defaults[key];
      }
      continue;
    }
    if (args[key] === null) {
      throw invalidAuditArgument(`field ${key} must not be null`);
    }
    parsed[key] = rule(args[key]);
  }
}

/**
 * Parses arguments against a schema, or throws `INVALID_ARGUMENT`.
 * @param {unknown} args
 * @param {AuditSchema} schema
 * @returns {Record<string, any>}
 */
export function parseAuditArguments(args, schema) {
  if (!isPlainRecord(args)) {
    throw invalidAuditArgument('arguments must be an object');
  }
  refuseUnknownFields(args, schema);
  const parsed = {};
  readRequiredFields(args, schema, parsed);
  readOptionalFields(args, schema, parsed);
  schema.refine?.(parsed);
  return parsed;
}

/**
 * Rule for a list of objects of a given schema with size bounds.
 * @param {AuditSchema} itemSchema
 * @param {number} minItems
 * @param {number} maxItems
 * @returns {AuditFieldRule}
 */
export function listOfRule(itemSchema, minItems, maxItems) {
  return (value) => {
    if (!Array.isArray(value) || value.length < minItems || value.length > maxItems) {
      throw invalidAuditArgument(`list must have ${minItems} to ${maxItems} items`);
    }
    return value.map((item) => parseAuditArguments(item, itemSchema));
  };
}
