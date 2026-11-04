import { RowErrorCode, inventoryRowErrorCode } from '../targets/field-kinds.mjs';

/**
 * Row error entries (doc §6.2): `{ record, line, column, field, code, value }`.
 */

/**
 * @typedef {object} ErrorEntry
 * @property {number} record
 * @property {number} line
 * @property {string | null} column source of the mapping, or null
 * @property {string | null} field
 * @property {string} code
 * @property {string | null} value
 */

/**
 * @param {{ record: number, line: number }} record
 * @param {{ column: string | null, field: string | null, code: string, value: string | null }} detail
 * @returns {ErrorEntry}
 */
export function errorEntry(record, detail) {
  return {
    record: record.record,
    line: record.line,
    column: detail.column,
    field: detail.field,
    code: detail.code,
    value: detail.value,
  };
}

/**
 * Width mismatch: the value is the number of fields in decimal.
 * @param {import('../csv/csv-document.mjs').DataRecord} record
 * @returns {ErrorEntry}
 */
export function columnCountEntry(record) {
  return errorEntry(record, { column: null, field: null, code: RowErrorCode.COLUMN_COUNT, value: String(record.fields.length) });
}

/**
 * Conversion failure of one cell.
 * @param {{ record: number, line: number }} record
 * @param {{ source: string, field: string }} pair
 * @param {string} code
 * @param {string} cell trimmed cell
 * @returns {ErrorEntry}
 */
export function conversionEntry(record, pair, code, cell) {
  return errorEntry(record, { column: pair.source, field: pair.field, code, value: cell });
}

/**
 * Required field without value.
 * @param {{ record: number, line: number }} record
 * @param {string} field
 * @param {string | null} source
 * @returns {ErrorEntry}
 */
export function missingValueEntry(record, field, source) {
  return errorEntry(record, { column: source, field, code: RowErrorCode.MISSING_VALUE, value: null });
}

/**
 * Refusal of inventory.
 * @param {{ record: number, line: number }} record
 * @param {string} inventoryError
 * @returns {ErrorEntry}
 */
export function inventoryRefusalEntry(record, inventoryError) {
  return errorEntry(record, { column: null, field: null, code: inventoryRowErrorCode(inventoryError), value: null });
}

/**
 * Copy of an entry (reports are never shared by reference).
 * @param {ErrorEntry} entry
 * @returns {ErrorEntry}
 */
export function copyErrorEntry(entry) {
  return { ...entry };
}
