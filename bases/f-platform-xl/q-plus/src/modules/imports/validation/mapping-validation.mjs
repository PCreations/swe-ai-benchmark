import { convertCell } from '../conversion/cell-converter.mjs';
import { isMalformedPositionalSource } from '../domain/column-source.mjs';
import { rejectMalformedWhen } from '../errors/imports-operation-error.mjs';
import { normalizeColumnName, trimSpacesAndTabs } from '../support/cell-trimming.mjs';
import { countCodePoints } from '../support/code-point-strings.mjs';
import { findTargetField } from '../targets/import-targets.mjs';
import { hasExactKeys } from './imports-argument-schema.mjs';
import { ImportsLimits } from './imports-operation-schemas.mjs';

/**
 * Element-level checks of `imports.create_mapping` (doc §8.1, control 1).
 * Every refusal is INVALID_ARGUMENT.
 */

/**
 * Accepts a `source`: a string whose trimmed form has 1 to 64 code points
 * and is a valid `#n` when it starts with `#`. Returns the stored form
 * (trimmed then NFC).
 * @param {unknown} source
 * @returns {string}
 */
function acceptSource(source) {
  rejectMalformedWhen(typeof source !== 'string');
  const trimmed = trimSpacesAndTabs(source);
  const length = countCodePoints(trimmed);
  rejectMalformedWhen(length < 1 || length > ImportsLimits.MAX_SOURCE_LENGTH);
  const normalized = normalizeColumnName(source);
  rejectMalformedWhen(isMalformedPositionalSource(normalized));
  return normalized;
}

/**
 * Accepts a `field` name of the target.
 * @param {unknown} field
 * @param {string} target
 * @returns {import('../targets/import-targets.mjs').TargetField}
 */
function acceptTargetField(field, target) {
  rejectMalformedWhen(typeof field !== 'string');
  const definition = findTargetField(target, field);
  rejectMalformedWhen(definition === undefined);
  return definition;
}

/**
 * Rejects a list in which a field appears twice.
 * @param {Array<{ field: string }>} entries
 */
function rejectRepeatedFields(entries) {
  const fields = new Set(entries.map((entry) => entry.field));
  rejectMalformedWhen(fields.size !== entries.length);
}

/**
 * Checks and normalises `columns`.
 * @param {unknown[]} columns
 * @param {string} target
 * @returns {Array<{ source: string, field: string }>}
 */
export function acceptMappingColumns(columns, target) {
  rejectMalformedWhen(columns.length < 1 || columns.length > ImportsLimits.MAX_MAPPING_COLUMNS);
  const accepted = columns.map((element) => {
    rejectMalformedWhen(!hasExactKeys(element, ['source', 'field']));
    const source = acceptSource(element.source);
    return { source, field: acceptTargetField(element.field, target).name };
  });
  rejectRepeatedFields(accepted);
  return accepted;
}

/**
 * Checks and normalises `defaults`: each value must be a string, non-empty
 * once trimmed, and convertible with the mapping options.
 * @param {unknown[]} defaults
 * @param {string} target
 * @param {import('../conversion/cell-converter.mjs').ConversionOptions} options
 * @returns {Array<{ field: string, value: string }>}
 */
export function acceptMappingDefaults(defaults, target, options) {
  rejectMalformedWhen(defaults.length > ImportsLimits.MAX_MAPPING_DEFAULTS);
  const accepted = defaults.map((element) => {
    rejectMalformedWhen(!hasExactKeys(element, ['field', 'value']));
    const definition = acceptTargetField(element.field, target);
    rejectMalformedWhen(typeof element.value !== 'string');
    const value = trimSpacesAndTabs(element.value);
    rejectMalformedWhen(value === '' || !convertCell(value, definition, options).ok);
    return { field: definition.name, value };
  });
  rejectRepeatedFields(accepted);
  return accepted;
}
