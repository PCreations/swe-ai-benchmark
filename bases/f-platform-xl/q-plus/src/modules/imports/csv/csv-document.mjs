import { ParseErrorReason, stripByteOrderMark } from './csv-characters.mjs';
import { chooseSeparator } from './delimiter-detection.mjs';
import { analyzeHeader } from './header-analysis.mjs';
import { tokenizeCsv } from './csv-tokenizer.mjs';

/**
 * Whole-file reading: BOM, separator, records, header and width
 * (doc §5.1 to §5.3).
 */

/**
 * @typedef {object} DataRecord
 * @property {number} record 1-based data record number
 * @property {number} line physical line where the record starts
 * @property {string[]} fields raw fields (not trimmed)
 */

/**
 * @typedef {object} CsvDocument
 * @property {string} delimiter separator used (even on failure)
 * @property {string[] | null} columns header names, or null
 * @property {number} width
 * @property {DataRecord[]} records
 * @property {{ reason: string, line: number } | null} parseError
 */

/**
 * A document for a read error: no columns, width 0, no records.
 * @param {string} delimiter
 * @param {string} reason
 * @param {number} line
 * @returns {CsvDocument}
 */
function failedDocument(delimiter, reason, line) {
  return { delimiter, columns: null, width: 0, records: [], parseError: { reason, line } };
}

/**
 * Numbers data records from 1.
 * @param {Array<{ line: number, fields: string[] }>} raw
 * @returns {DataRecord[]}
 */
function numberDataRecords(raw) {
  return raw.map((entry, index) => ({ record: index + 1, line: entry.line, fields: entry.fields }));
}

/**
 * Builds the document of a file whose first record is the header.
 * @param {string} delimiter
 * @param {Array<{ line: number, fields: string[] }>} raw at least one record
 * @returns {CsvDocument}
 */
function documentWithHeader(delimiter, raw) {
  const [header, ...data] = raw;
  const analysis = analyzeHeader(header.fields);
  if (!analysis.ok) {
    return failedDocument(delimiter, analysis.reason, header.line);
  }
  const { columns } = analysis;
  return { delimiter, columns, width: columns.length, records: numberDataRecords(data), parseError: null };
}

/**
 * Builds the document of a file without header: the width is the number
 * of fields of the first record.
 * @param {string} delimiter
 * @param {Array<{ line: number, fields: string[] }>} raw at least one record
 * @returns {CsvDocument}
 */
function documentWithoutHeader(delimiter, raw) {
  return { delimiter, columns: null, width: raw[0].fields.length, records: numberDataRecords(raw), parseError: null };
}

/**
 * Reads a whole CSV content. A record of a different width is not a read
 * error (it becomes a `column_count` row error at validation).
 * @param {string} content file content (already decoded)
 * @param {{ delimiter: string, hasHeader: boolean }} options
 * @returns {CsvDocument}
 */
export function readCsvDocument(content, options) {
  const text = stripByteOrderMark(content);
  const delimiter = chooseSeparator(text, options.delimiter);
  const { records, error } = tokenizeCsv(text, delimiter);
  if (error !== null) {
    return failedDocument(delimiter, error.reason, error.line);
  }
  if (records.length === 0) {
    return failedDocument(delimiter, ParseErrorReason.EMPTY_FILE, 1);
  }
  return options.hasHeader ? documentWithHeader(delimiter, records) : documentWithoutHeader(delimiter, records);
}
