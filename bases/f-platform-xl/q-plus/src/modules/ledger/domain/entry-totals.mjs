/**
 * Totals and balance of an entry (§3.2): exact integer sums, no rounding (§3.4-7).
 */
import { creditAmountOf, debitAmountOf } from './entry-line.mjs';

/**
 * @typedef {{ debit: number, credit: number }} SideTotals
 */

/**
 * Sum of debit amounts and sum of credit amounts.
 * @param {LineRecord[]} lines
 * @returns {SideTotals}
 */
export function totalsOfLines(lines) {
  let debit = 0;
  let credit = 0;
  for (const line of lines) {
    debit += debitAmountOf(line);
    credit += creditAmountOf(line);
  }
  return { debit, credit };
}

/**
 * An entry is balanced when its debit total equals its credit total.
 * @param {LineRecord[]} lines
 * @returns {boolean}
 */
export function areLinesBalanced(lines) {
  const totals = totalsOfLines(lines);
  return totals.debit === totals.credit;
}

/**
 * Adds side totals.
 * @param {SideTotals} left
 * @param {SideTotals} right
 * @returns {SideTotals}
 */
export function addSideTotals(left, right) {
  return { debit: left.debit + right.debit, credit: left.credit + right.credit };
}
