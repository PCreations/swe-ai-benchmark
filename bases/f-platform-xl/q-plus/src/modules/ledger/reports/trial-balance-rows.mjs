/**
 * Per-account movements of the trial balance (§4.13): opening balance before `from`, debit and
 * credit within `[from, to]`, closing balance. Lines after `to` are ignored.
 */
import { creditAmountOf, debitAmountOf, signedAmountOf } from '../domain/entry-line.mjs';
import { collectPostedLines } from '../domain/posted-lines.mjs';
import { accountsByCode } from '../domain/organization.mjs';

/**
 * @typedef {object} TrialRow
 * @property {string} account
 * @property {string} name
 * @property {string} type
 * @property {number} opening
 * @property {number} debit
 * @property {number} credit
 * @property {number} closing
 */

/**
 * @returns {{opening: number, debit: number, credit: number}}
 */
function emptyMovement() {
  return { opening: 0, debit: 0, credit: 0 };
}

/**
 * Adds one posted line to the movement of its account.
 * @param {{opening: number, debit: number, credit: number}} movement mutated
 * @param {PostedLine} line
 * @param {{from: string, to: string}} range periods
 */
export function accumulateTrialLine(movement, line, range) {
  if (line.period < range.from) {
    movement.opening += signedAmountOf(line);
  } else if (line.period <= range.to) {
    movement.debit += debitAmountOf(line);
    movement.credit += creditAmountOf(line);
  }
}

/**
 * Movements by account code over the posted lines.
 * @param {OrganizationState} organization
 * @param {{from: string, to: string}} range
 * @returns {Map<string, {opening: number, debit: number, credit: number}>}
 */
export function movementsByAccount(organization, range) {
  const movements = new Map();
  for (const line of collectPostedLines(organization)) {
    if (!movements.has(line.account)) {
      movements.set(line.account, emptyMovement());
    }
    accumulateTrialLine(movements.get(line.account), line, range);
  }
  return movements;
}

/**
 * One row per account (active or archived), sorted by code.
 * @param {OrganizationState} organization
 * @param {{from: string, to: string}} range
 * @returns {TrialRow[]}
 */
export function buildAllTrialRows(organization, range) {
  const movements = movementsByAccount(organization, range);
  return accountsByCode(organization).map((account) => {
    const movement = movements.get(account.code) ?? emptyMovement();
    return {
      account: account.code,
      name: account.name,
      type: account.type,
      opening: movement.opening,
      debit: movement.debit,
      credit: movement.credit,
      closing: movement.opening + movement.debit - movement.credit,
    };
  });
}

/**
 * A row whose opening, debit and credit are all zero.
 * @param {TrialRow} row
 * @returns {boolean}
 */
export function isZeroTrialRow(row) {
  return row.opening === 0 && row.debit === 0 && row.credit === 0;
}
