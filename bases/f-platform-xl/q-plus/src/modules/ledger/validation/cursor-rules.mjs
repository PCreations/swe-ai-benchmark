/**
 * Pagination cursors (shape rules).
 *
 * - entry list cursor `<date>~<entry_id>` (§4.10);
 * - account ledger cursor `<date>~<number>~<line>` (§4.14).
 */
import { invalidArgument } from '../errors/ledger-error.mjs';
import { isValidDate } from './calendar.mjs';
import { CURSOR_SEPARATOR, ENTRY_ID_PATTERN, LEDGER_CURSOR_PATTERN } from './patterns.mjs';

/**
 * @typedef {{ date: string, entryId: string }} EntryCursor
 * @typedef {{ date: string, number: number, line: number }} LedgerCursor
 */

/**
 * Parses an entry list cursor.
 * @param {unknown} value
 * @returns {EntryCursor}
 */
export function entryCursorRule(value) {
  if (typeof value !== 'string') {
    throw invalidArgument('cursor must be a string');
  }
  const parts = value.split(CURSOR_SEPARATOR);
  if (parts.length !== 2 || !isValidDate(parts[0]) || !ENTRY_ID_PATTERN.test(parts[1])) {
    throw invalidArgument('cursor is malformed');
  }
  return { date: parts[0], entryId: parts[1] };
}

/**
 * Parses an account ledger cursor.
 * @param {unknown} value
 * @returns {LedgerCursor}
 */
export function ledgerCursorRule(value) {
  const match = typeof value === 'string' ? LEDGER_CURSOR_PATTERN.exec(value) : null;
  if (match === null || !isValidDate(match[1])) {
    throw invalidArgument('cursor is malformed');
  }
  return { date: match[1], number: Number(match[2]), line: Number(match[3]) };
}

/**
 * Renders the key of an entry list item as a cursor.
 * @param {string} date
 * @param {string} entryId
 * @returns {string}
 */
export function formatEntryCursor(date, entryId) {
  return `${date}${CURSOR_SEPARATOR}${entryId}`;
}

/**
 * Renders the key of an account ledger row as a cursor.
 * @param {string} date
 * @param {number} number
 * @param {number} line
 * @returns {string}
 */
export function formatLedgerCursor(date, number, line) {
  return [date, String(number), String(line)].join(CURSOR_SEPARATOR);
}
