/**
 * Movements of the general ledger of one account (§4.14): opening balance, rows with running
 * balance over the whole interval, totals.
 */
import { creditAmountOf, debitAmountOf, signedAmountOf } from '../domain/entry-line.mjs';
import { collectAccountLines } from '../domain/posted-lines.mjs';
import { isWithin } from '../domain/periods.mjs';
import { compareCodePoints } from '../domain/compare.mjs';

/**
 * @typedef {object} LedgerRow
 * @property {string} date
 * @property {string} entry_id
 * @property {number} number
 * @property {number} line
 * @property {string} memo
 * @property {string} label
 * @property {number} debit
 * @property {number} credit
 * @property {number} balance running balance after the row
 */

/**
 * @typedef {object} AccountMovements
 * @property {number} opening
 * @property {LedgerRow[]} rows
 * @property {number} totalDebit
 * @property {number} totalCredit
 * @property {number} closing
 */

/**
 * Builds a ledger row and its running balance.
 * @param {PostedLine} line
 * @param {number} balance balance after this line
 * @returns {LedgerRow}
 */
export function toLedgerRow(line, balance) {
  return {
    date: line.date,
    entry_id: line.entry_id,
    number: line.number,
    line: line.line,
    memo: line.memo,
    label: line.label,
    debit: debitAmountOf(line),
    credit: creditAmountOf(line),
    balance,
  };
}

/**
 * Computes the movements of an account between two dates.
 * @param {OrganizationState} organization
 * @param {{account: string, from: string, to: string}} query
 * @returns {AccountMovements}
 */
export function computeAccountMovements(organization, query) {
  const lines = collectAccountLines(organization, query.account);
  const opening = lines
    .filter((line) => line.date < query.from)
    .reduce((sum, line) => sum + signedAmountOf(line), 0);
  const result = { opening, rows: [], totalDebit: 0, totalCredit: 0, closing: opening };
  for (const line of lines.filter((candidate) => isWithin(candidate.date, query.from, query.to))) {
    result.closing += signedAmountOf(line);
    result.totalDebit += debitAmountOf(line);
    result.totalCredit += creditAmountOf(line);
    result.rows.push(toLedgerRow(line, result.closing));
  }
  return result;
}

/**
 * Whether a row comes strictly after a cursor key (date as string, then numbers as integers).
 * @param {LedgerRow} row
 * @param {LedgerCursor} cursor
 * @returns {boolean}
 */
export function isRowAfterLedgerCursor(row, cursor) {
  const byDate = compareCodePoints(row.date, cursor.date);
  if (byDate !== 0) {
    return byDate > 0;
  }
  if (row.number !== cursor.number) {
    return row.number > cursor.number;
  }
  return row.line > cursor.line;
}
