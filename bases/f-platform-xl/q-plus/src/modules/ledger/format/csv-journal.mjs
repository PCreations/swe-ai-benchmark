/**
 * CSV rendering of the journal (§4.15 `csv`): `,` separator, `\r\n` after every row, exact header.
 */
import { formatCentsAsUnits } from './money.mjs';

/** Exact header row. */
export const CSV_JOURNAL_HEADER = 'number,date,entry_id,memo,line,account,label,debit,credit';

/** Row terminator. */
export const CSV_ROW_END = '\r\n';

/**
 * Quotes a field containing `,` or `"`, doubling its quotes; other fields are written as is.
 * @param {string} field
 * @returns {string}
 */
export function escapeCsvJournalField(field) {
  if (field.includes(',') || field.includes('"')) {
    return `"${field.replaceAll('"', '""')}"`;
  }
  return field;
}

/**
 * One CSV row for one line of an entry.
 * @param {EntryRecord} entry
 * @param {LineRecord} line
 * @param {number} index 0-based line position
 * @returns {string}
 */
export function csvJournalRow(entry, line, index) {
  const amount = formatCentsAsUnits(line.amount);
  const fields = [
    String(entry.number),
    entry.date,
    entry.entry_id,
    entry.memo,
    String(index + 1),
    line.account,
    line.label,
    line.side === 'debit' ? amount : '',
    line.side === 'credit' ? amount : '',
  ];
  return fields.map((field) => escapeCsvJournalField(field)).join(',');
}

/**
 * Whole CSV content; an empty export is the header alone.
 * @param {JournalSelection} selection
 * @returns {string}
 */
export function renderCsvJournal(selection) {
  const rows = [CSV_JOURNAL_HEADER];
  for (const entry of selection.entries) {
    entry.lines.forEach((line, index) => rows.push(csvJournalRow(entry, line, index)));
  }
  return rows.map((row) => row + CSV_ROW_END).join('');
}
