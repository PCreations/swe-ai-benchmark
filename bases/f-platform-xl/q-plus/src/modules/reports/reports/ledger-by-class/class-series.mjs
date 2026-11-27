import { groupFor } from '../../shared/collections.mjs';
import { enumerateMonths, lastDayOfMonth, shiftMonth } from '../../time/month-arithmetic.mjs';
import { CLASS_LABELS } from './ledger-by-class-params.mjs';

/** Per-class balance series over consecutive periods (doc §5.7). */

/** Classes having at least one account, restricted to `onlyClass`, ascending. */
export function presentClasses(accounts, onlyClass) {
  const classes = new Set(accounts.map((account) => account.class));
  return [...classes].filter((value) => onlyClass === null || value === onlyClass).sort((a, b) => a - b);
}

/**
 * Debit and credit sums by "class|period".
 * @param {object[]} movements period movements of the ledger api
 * @returns {Map<string, { debit: number, credit: number }>}
 */
export function sumMovementsByClassPeriod(movements) {
  const sums = new Map();
  for (const movement of movements) {
    const key = `${movement.account.charAt(0)}|${movement.period}`;
    const cell = groupFor(sums, key, () => ({ debit: 0, credit: 0 }));
    cell.debit += movement.debit;
    cell.credit += movement.credit;
  }
  return sums;
}

/**
 * Opening balance of a class at the start of a period: sum of the account
 * balances at the last day of the previous month.
 * @param {object} ledger reader
 * @param {string[]} codes accounts of the class
 */
export function classOpeningBalance(ledger, org, codes, period) {
  const date = lastDayOfMonth(shiftMonth(period, -1));
  return codes.reduce((sum, code) => sum + ledger.balanceAt(org, code, date), 0);
}

/**
 * Every period line of one class, chained: closing = opening + debit − credit,
 * and each closing is the opening of the next period.
 * @param {number} opening opening of the first period
 * @param {Map<string, { debit: number, credit: number }>} sums
 */
export function classSeries(classNumber, opening, periods, sums) {
  const lines = [];
  let balance = opening;
  for (const period of periods) {
    const cell = sums.get(`${classNumber}|${period}`) ?? { debit: 0, credit: 0 };
    const closing = balance + cell.debit - cell.credit;
    lines.push({
      class: classNumber,
      label: CLASS_LABELS[classNumber],
      period,
      opening_cents: balance,
      debit_cents: cell.debit,
      credit_cents: cell.credit,
      closing_cents: closing,
    });
    balance = closing;
  }
  return lines;
}

/**
 * Series of every considered class.
 * @param {object} ledger reader
 * @returns {object[][]} one series per class, ascending
 */
export function buildClassSeries(ledger, org, params) {
  const accounts = ledger.accounts(org);
  const periods = enumerateMonths(params.from_period, params.to_period);
  const sums = sumMovementsByClassPeriod(ledger.periodMovements(org, params.from_period, params.to_period));
  return presentClasses(accounts, params.class).map((classNumber) => {
    const codes = accounts.filter((account) => account.class === classNumber).map((account) => account.code);
    return classSeries(classNumber, classOpeningBalance(ledger, org, codes, params.from_period), periods, sums);
  });
}
