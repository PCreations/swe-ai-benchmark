/**
 * Reads of `ledger` used by the reports (doc §3.4), through the `api`
 * documented in ledger §6. Only posted entries are visible through it.
 *
 * @typedef {object} AccountFacts
 * @property {string} code
 * @property {string} name
 * @property {string} type
 * @property {number} class first digit of the code
 *
 * @typedef {object} PeriodMovement
 * @property {string} account
 * @property {string} period
 * @property {number} debit
 * @property {number} credit
 */

/** Class of an account: the first digit of its code. */
export function accountClass(code) {
  return Number(code.charAt(0));
}

/** @param {object} account element of `api.accounts` */
export function toAccountFacts(account) {
  return { code: account.code, name: account.name, type: account.type, class: accountClass(account.code) };
}

/**
 * @param {object} api ledger api
 * @returns {object} the ledger reader
 */
export function createLedgerReader(api) {
  return Object.freeze({
    /** @returns {AccountFacts[]} */
    accounts: (org) => api.accounts(org).map(toAccountFacts),
    /** @returns {number} signed balance, positive on the debit side */
    balanceAt: (org, code, date) => api.balanceAt(org, code, date),
    /** @returns {PeriodMovement[]} */
    periodMovements: (org, fromPeriod, toPeriod) => api.periodBalances(org, fromPeriod, toPeriod),
  });
}
