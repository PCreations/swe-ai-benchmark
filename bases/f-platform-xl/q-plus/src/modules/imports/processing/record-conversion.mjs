import { convertCell } from '../conversion/cell-converter.mjs';
import { columnCountEntry, conversionEntry, missingValueEntry } from '../domain/error-entry.mjs';
import { trimSpacesAndTabs } from '../support/cell-trimming.mjs';
import { requiredTargetFields } from '../targets/import-targets.mjs';
import { sourceOfField } from './resolved-mapping.mjs';
import { RowValues } from './row-values.mjs';

/**
 * Steps 1 to 5 of the processing of one data record (doc §6.2): width,
 * conversion, defaults, required fields. Step 6 (the inventory write) is in
 * import-pass.mjs.
 */

/**
 * @typedef {object} RecordConversion
 * @property {import('../domain/error-entry.mjs').ErrorEntry[]} errors
 * @property {Map<string, string | number>} values converted values by field name
 */

/**
 * Step 2: converts each mapped cell in mapping order; an empty trimmed cell
 * means "no value".
 * @param {import('../csv/csv-document.mjs').DataRecord} record
 * @param {import('./resolved-mapping.mjs').ResolvedMapping} resolved
 * @param {RowValues} row
 */
function convertMappedCells(record, resolved, row) {
  for (const column of resolved.columns) {
    const cell = trimSpacesAndTabs(record.fields[column.index]);
    if (cell === '') {
      continue;
    }
    const result = convertCell(cell, column.field, resolved.options);
    if (result.ok) {
      row.assign(column.field.name, result.value);
    } else {
      const pair = { source: column.source, field: column.field.name };
      row.fail(column.field.name, conversionEntry(record, pair, result.code, cell));
    }
  }
}

/**
 * Step 3: each field without value and not in error takes its default.
 * @param {RowValues} row
 * @param {Map<string, string | number>} defaults
 */
function applyDefaults(row, defaults) {
  for (const [field, value] of defaults) {
    if (row.isUnset(field)) {
      row.assign(field, value);
    }
  }
}

/**
 * Step 4: missing required fields, in target table order.
 * @param {import('../csv/csv-document.mjs').DataRecord} record
 * @param {import('./resolved-mapping.mjs').ResolvedMapping} resolved
 * @param {RowValues} row
 */
function reportMissingRequired(record, resolved, row) {
  for (const field of requiredTargetFields(resolved.target)) {
    if (row.isUnset(field.name)) {
      row.report(missingValueEntry(record, field.name, sourceOfField(resolved, field.name)));
    }
  }
}

/**
 * Converts one data record. The record goes on to step 6 only when
 * `errors` is empty.
 * @param {import('../csv/csv-document.mjs').DataRecord} record
 * @param {import('./resolved-mapping.mjs').ResolvedMapping} resolved
 * @param {number} width
 * @returns {RecordConversion}
 */
export function convertDataRecord(record, resolved, width) {
  if (record.fields.length !== width) {
    return { errors: [columnCountEntry(record)], values: new Map() };
  }
  const row = new RowValues();
  convertMappedCells(record, resolved, row);
  applyDefaults(row, resolved.defaults);
  reportMissingRequired(record, resolved, row);
  return { errors: row.errors, values: row.values };
}
