import { escapeCsvField } from './csv-cells.mjs';

/**
 * Assembly of a CSV document (doc §2.6): comma separator, CRLF after every
 * line including the header and the last line.
 */

const CSV_LINE_END = '\r\n';

/** One CSV line from raw field texts. */
export function csvLine(fields) {
  return fields.map(escapeCsvField).join(',') + CSV_LINE_END;
}

/** A CSV record: the row type followed by its cells. */
export function csvRecord(rowType, cells) {
  return [rowType, ...cells];
}

/**
 * The full CSV text.
 * @param {readonly string[]} header column names, starting with row_type
 */
export function renderCsvDocument(header, records) {
  return csvLine(header) + records.map(csvLine).join('');
}
