import { convertCell } from '../conversion/cell-converter.mjs';
import { resolveColumnIndex } from '../domain/column-source.mjs';
import { findTargetField } from '../targets/import-targets.mjs';

/**
 * A mapping bound to the columns of one import (doc §6.1, "Résolution").
 */

/**
 * @typedef {object} ResolvedColumn
 * @property {string} source normalised source (reported as `column`)
 * @property {import('../targets/import-targets.mjs').TargetField} field
 * @property {number} index zero-based column index in the file
 */

/**
 * @typedef {object} ResolvedMapping
 * @property {string} target
 * @property {ResolvedColumn[]} columns in mapping order
 * @property {Map<string, string | number>} defaults converted default per field name
 * @property {import('../conversion/cell-converter.mjs').ConversionOptions} options
 */

/**
 * Converted defaults of a mapping, keyed by field name. Defaults were
 * checked convertible when the mapping was created.
 * @param {import('../domain/mapping-profile.mjs').MappingProfile} mapping
 * @returns {Map<string, string | number>}
 */
function convertedDefaults(mapping) {
  const defaults = new Map();
  for (const { field, value } of mapping.defaults) {
    const result = convertCell(value, findTargetField(mapping.target, field), mapping);
    defaults.set(field, result.value);
  }
  return defaults;
}

/**
 * Binds a mapping to an import. Returns null when a source does not
 * resolve (`#n` beyond the width, unknown name, or name without header).
 * @param {import('../domain/mapping-profile.mjs').MappingProfile} mapping
 * @param {{ columns: string[] | null, column_count: number }} batch
 * @returns {ResolvedMapping | null}
 */
export function resolveMapping(mapping, batch) {
  const columns = [];
  for (const pair of mapping.columns) {
    const index = resolveColumnIndex(pair.source, batch);
    if (index < 0) {
      return null;
    }
    columns.push({ source: pair.source, field: findTargetField(mapping.target, pair.field), index });
  }
  return {
    target: mapping.target,
    columns,
    defaults: convertedDefaults(mapping),
    options: { decimal_separator: mapping.decimal_separator, date_format: mapping.date_format },
  };
}

/**
 * Source of the column pair feeding a field, or null.
 * @param {ResolvedMapping} resolved
 * @param {string} fieldName
 * @returns {string | null}
 */
export function sourceOfField(resolved, fieldName) {
  const column = resolved.columns.find((entry) => entry.field.name === fieldName);
  return column === undefined ? null : column.source;
}
