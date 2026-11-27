import { requiredTargetFields } from '../targets/import-targets.mjs';

/**
 * Mapping profile entity (doc §6.1, §7.1).
 */

/**
 * @typedef {object} MappingProfile
 * @property {string} mapping_id
 * @property {string} target
 * @property {Array<{ source: string, field: string }>} columns normalised sources
 * @property {Array<{ field: string, value: string }>} defaults trimmed values
 * @property {string} decimal_separator
 * @property {string} date_format
 * @property {string} created_at
 */

/**
 * Builds a mapping from validated, normalised parts.
 * @param {object} values validated arguments
 * @param {Array<{ source: string, field: string }>} columns
 * @param {Array<{ field: string, value: string }>} defaults
 * @param {string} at
 * @returns {MappingProfile}
 */
export function newMappingProfile(values, columns, defaults, at) {
  return {
    mapping_id: values.mapping_id,
    target: values.target,
    columns,
    defaults,
    decimal_separator: values.decimal_separator,
    date_format: values.date_format,
    created_at: at,
  };
}

/**
 * The mapping view (a deep copy).
 * @param {MappingProfile} mapping
 * @returns {MappingProfile}
 */
export function mappingProfileView(mapping) {
  return {
    mapping_id: mapping.mapping_id,
    target: mapping.target,
    columns: mapping.columns.map(({ source, field }) => ({ source, field })),
    defaults: mapping.defaults.map(({ field, value }) => ({ field, value })),
    decimal_separator: mapping.decimal_separator,
    date_format: mapping.date_format,
    created_at: mapping.created_at,
  };
}

/**
 * True when every required field of the target is covered by a column or
 * a default.
 * @param {string} target
 * @param {Array<{ field: string }>} columns
 * @param {Array<{ field: string }>} defaults
 * @returns {boolean}
 */
export function coversRequiredFields(target, columns, defaults) {
  const covered = new Set([...columns, ...defaults].map((entry) => entry.field));
  return requiredTargetFields(target).every((field) => covered.has(field.name));
}
