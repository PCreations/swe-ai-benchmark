/**
 * CSV output of error entries (doc §8.11, "Format CSV").
 *
 * Separator `,`, every line terminated by CRLF, fixed header line, `null`
 * as an empty field, numbers in decimal. A field containing `,`, `"`, CR or
 * LF is quoted with its quotes doubled; no other field is quoted.
 */

const ERROR_CSV_COLUMNS = Object.freeze(['record', 'line', 'column', 'field', 'code', 'value']);
const CSV_LINE_END = '\r\n';
const NEEDS_QUOTING = /[,"\r\n]/;

/**
 * Text of one CSV field.
 * @param {string | number | null} value
 * @returns {string}
 */
export function formatCsvField(value) {
  if (value === null || value === undefined) {
    return '';
  }
  const text = String(value);
  return NEEDS_QUOTING.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/**
 * One CSV line (with its CRLF).
 * @param {Array<string | number | null>} values
 * @returns {string}
 */
function formatCsvLine(values) {
  return values.map(formatCsvField).join(',') + CSV_LINE_END;
}

/**
 * Error entries as CSV text, header included even without entries.
 * @param {Array<Record<string, string | number | null>>} entries
 * @returns {string}
 */
export function formatErrorEntriesCsv(entries) {
  const lines = [formatCsvLine(ERROR_CSV_COLUMNS)];
  for (const entry of entries) {
    lines.push(formatCsvLine(ERROR_CSV_COLUMNS.map((column) => entry[column])));
  }
  return lines.join('');
}
