import { ImportStatus } from './import-status.mjs';
import { reportSummary } from './pass-report.mjs';

/**
 * Import entity (doc §7.2): the uploaded file, its parsed records, its
 * status and its last report.
 */

/**
 * @typedef {object} ImportBatch
 * @property {string} import_id
 * @property {string} target
 * @property {string} status
 * @property {string} delimiter
 * @property {boolean} has_header
 * @property {string[] | null} columns
 * @property {number} column_count
 * @property {import('../csv/csv-document.mjs').DataRecord[]} data_records
 * @property {string} created_at
 * @property {string | null} mapping_id
 * @property {import('./pass-report.mjs').PassReport | null} report
 * @property {{ reason: string, line: number } | null} parse_error
 */

/**
 * Builds an import from a read document.
 * @param {{ import_id: string, target: string, has_header: boolean }} values
 * @param {import('../csv/csv-document.mjs').CsvDocument} document
 * @param {string} at
 * @returns {ImportBatch}
 */
export function newImportBatch(values, document, at) {
  const failed = document.parseError !== null;
  return {
    import_id: values.import_id,
    target: values.target,
    status: failed ? ImportStatus.FAILED : ImportStatus.UPLOADED,
    delimiter: document.delimiter,
    has_header: values.has_header,
    columns: document.columns,
    column_count: document.width,
    data_records: document.records,
    created_at: at,
    mapping_id: null,
    report: null,
    parse_error: document.parseError,
  };
}

/**
 * The twelve-key import view.
 * @param {ImportBatch} batch
 * @returns {object}
 */
export function importBatchView(batch) {
  return {
    import_id: batch.import_id,
    target: batch.target,
    status: batch.status,
    delimiter: batch.delimiter,
    has_header: batch.has_header,
    columns: batch.columns === null ? null : [...batch.columns],
    column_count: batch.column_count,
    records: batch.data_records.length,
    created_at: batch.created_at,
    mapping_id: batch.mapping_id,
    report: batch.report === null ? null : reportSummary(batch.report),
    parse_error: batch.parse_error === null ? null : { ...batch.parse_error },
  };
}

/**
 * Row of `list_imports`.
 * @param {ImportBatch} batch
 * @returns {object}
 */
export function importBatchListRow(batch) {
  return {
    import_id: batch.import_id,
    target: batch.target,
    status: batch.status,
    records: batch.data_records.length,
    created_at: batch.created_at,
  };
}

/**
 * Row of `preview`: the raw (untrimmed) fields of a data record.
 * @param {import('../csv/csv-document.mjs').DataRecord} record
 * @returns {object}
 */
export function previewRow(record) {
  return { record: record.record, line: record.line, fields: [...record.fields] };
}
