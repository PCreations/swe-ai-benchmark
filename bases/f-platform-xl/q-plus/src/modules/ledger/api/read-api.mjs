/**
 * In-process read interface for modules depending on `ledger` (§6). Functions are read-only,
 * synchronous, do not validate their arguments, consider posted entries only and return fresh
 * JSON values.
 */
import { signedAmountOf } from '../domain/entry-line.mjs';
import { accountsByCode } from '../domain/organization.mjs';
import { isWithin } from '../domain/periods.mjs';
import { collectAccountLines, collectPostedLines } from '../domain/posted-lines.mjs';
import { compareCodePoints } from '../domain/compare.mjs';
import { toAccountDescriptor } from '../format/account-view.mjs';

/**
 * Balance of an account over posted lines dated on or before `date` (0 for an unknown account).
 * @param {OrganizationState} organization
 * @param {string} code
 * @param {string} date
 * @returns {number}
 */
export function balanceAtDate(organization, code, date) {
  return collectAccountLines(organization, code)
    .filter((line) => line.date <= date)
    .reduce((sum, line) => sum + signedAmountOf(line), 0);
}

/**
 * Movements by (account, period) within an inclusive period range, without empty couples.
 * @param {OrganizationState} organization
 * @param {string} fromPeriod
 * @param {string} toPeriod
 * @returns {Array<{account: string, period: string, debit: number, credit: number, net: number}>}
 */
export function balancesByPeriod(organization, fromPeriod, toPeriod) {
  const cells = new Map();
  for (const line of collectPostedLines(organization)) {
    if (!isWithin(line.period, fromPeriod, toPeriod)) {
      continue;
    }
    const key = `${line.account}|${line.period}`;
    const cell = cells.get(key) ?? { account: line.account, period: line.period, debit: 0, credit: 0, net: 0 };
    cell[line.side] += line.amount;
    cell.net = cell.debit - cell.credit;
    cells.set(key, cell);
  }
  return [...cells.values()].sort(
    (a, b) => compareCodePoints(a.account, b.account) || compareCodePoints(a.period, b.period),
  );
}

/**
 * Posted lines dated within `[fromDate, toDate]`, sorted by date, number, line.
 * @param {OrganizationState} organization
 * @param {string} fromDate
 * @param {string} toDate
 * @returns {object[]}
 */
export function postedLinesBetween(organization, fromDate, toDate) {
  return collectPostedLines(organization)
    .filter((line) => isWithin(line.date, fromDate, toDate))
    .map((line) => ({
      date: line.date,
      number: line.number,
      entry_id: line.entry_id,
      line: line.line,
      account: line.account,
      side: line.side,
      amount: line.amount,
    }));
}

/**
 * Builds the `api` object of the module.
 * @param {LedgerStore} store
 * @returns {object}
 */
export function createLedgerReadApi(store) {
  return Object.freeze({
    closedThrough: (org) => store.read(org).closedThrough,
    accounts: (org) => accountsByCode(store.read(org)).map((account) => toAccountDescriptor(account)),
    balanceAt: (org, code, date) => balanceAtDate(store.read(org), code, date),
    periodBalances: (org, fromPeriod, toPeriod) => balancesByPeriod(store.read(org), fromPeriod, toPeriod),
    postedLines: (org, fromDate, toDate) => postedLinesBetween(store.read(org), fromDate, toDate),
  });
}
