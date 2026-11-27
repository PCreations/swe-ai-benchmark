/**
 * Aggregates of the trial balance (§4.13): `by_type`, `totals` and `net_income`.
 */
import { ACCOUNT_TYPES, isIncomeStatementType } from '../domain/account-types.mjs';

/**
 * Sums of the rows of one type.
 * @param {TrialRow[]} rows
 * @param {string} type
 * @returns {object}
 */
export function sumRowsOfType(rows, type) {
  const sums = { type, opening: 0, debit: 0, credit: 0, closing: 0 };
  for (const row of rows.filter((candidate) => candidate.type === type)) {
    sums.opening += row.opening;
    sums.debit += row.debit;
    sums.credit += row.credit;
    sums.closing += row.closing;
  }
  return sums;
}

/**
 * Exactly five aggregates, in the canonical type order.
 * @param {TrialRow[]} rows all rows, zero rows included
 * @returns {object[]}
 */
export function buildByType(rows) {
  return ACCOUNT_TYPES.map((type) => sumRowsOfType(rows, type));
}

/**
 * Positive part of a balance.
 * @param {number} balance
 * @returns {number}
 */
export function debitPart(balance) {
  return Math.max(balance, 0);
}

/**
 * Negative part of a balance, as a positive number.
 * @param {number} balance
 * @returns {number}
 */
export function creditPart(balance) {
  return Math.max(-balance, 0);
}

/**
 * Column totals of the trial balance.
 * @param {TrialRow[]} rows
 * @returns {object}
 */
export function buildTrialTotals(rows) {
  const totals = {
    opening_debit: 0, opening_credit: 0, debit: 0, credit: 0, closing_debit: 0, closing_credit: 0,
  };
  for (const row of rows) {
    totals.opening_debit += debitPart(row.opening);
    totals.opening_credit += creditPart(row.opening);
    totals.debit += row.debit;
    totals.credit += row.credit;
    totals.closing_debit += debitPart(row.closing);
    totals.closing_credit += creditPart(row.closing);
  }
  return totals;
}

/**
 * Result of the interval: Σ (credit − debit) on revenue and expense accounts.
 * @param {TrialRow[]} rows
 * @returns {number}
 */
export function computeNetIncome(rows) {
  return rows
    .filter((row) => isIncomeStatementType(row.type))
    .reduce((sum, row) => sum + row.credit - row.debit, 0);
}
