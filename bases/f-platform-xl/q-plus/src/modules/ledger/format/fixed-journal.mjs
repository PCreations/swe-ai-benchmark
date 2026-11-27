/**
 * Fixed-width rendering of the journal (§4.15 `fixed`): 154 code points per row followed by `\n`,
 * one `L` row per entry line and a final `T` row.
 */
import { blankField, compactDate, spacePadded, zeroPadded } from './fixed-width.mjs';

/** Width of every row, in code points. */
export const FIXED_ROW_WIDTH = 154;

/**
 * `L` row of one entry line.
 * @param {EntryRecord} entry
 * @param {LineRecord} line
 * @param {number} index 0-based line position
 * @returns {string}
 */
export function fixedLineRow(entry, line, index) {
  return [
    'L',
    zeroPadded(entry.number, 8),
    compactDate(entry.date),
    spacePadded(entry.entry_id, 40),
    zeroPadded(index + 1, 3),
    spacePadded(line.account, 8),
    line.side === 'debit' ? 'D' : 'C',
    zeroPadded(line.amount, 15),
    spacePadded(entry.memo, 40),
    spacePadded(line.label, 30),
  ].join('');
}

/**
 * `T` trailer row with the export totals.
 * @param {JournalSelection} selection
 * @returns {string}
 */
export function fixedTrailerRow(selection) {
  return [
    'T',
    zeroPadded(selection.entryCount, 8),
    zeroPadded(selection.lineCount, 8),
    zeroPadded(selection.debitTotal, 15),
    zeroPadded(selection.creditTotal, 15),
    blankField(107),
  ].join('');
}

/**
 * Whole fixed-width content; an empty export is the trailer alone.
 * @param {JournalSelection} selection
 * @returns {string}
 */
export function renderFixedJournal(selection) {
  const rows = [];
  for (const entry of selection.entries) {
    entry.lines.forEach((line, index) => rows.push(fixedLineRow(entry, line, index)));
  }
  rows.push(fixedTrailerRow(selection));
  return rows.map((row) => `${row}\n`).join('');
}
