/**
 * Account classification (§3.1): the five types, their normal side and the account statuses.
 */

/** The five account types, in the canonical order used by `by_type` (§4.13). */
export const ACCOUNT_TYPES = Object.freeze(['asset', 'liability', 'equity', 'revenue', 'expense']);

/** Statuses an account can have. */
export const ACCOUNT_STATUSES = Object.freeze(['active', 'archived']);

/** Status filters accepted by `list_accounts`. */
export const ACCOUNT_STATUS_FILTERS = Object.freeze(['active', 'archived', 'all']);

/** Status of a newly created account. */
export const ACTIVE_STATUS = 'active';

/** Status of an archived account. */
export const ARCHIVED_STATUS = 'archived';

/** Types whose normal balance is on the debit side. */
const DEBIT_NORMAL_TYPES = Object.freeze(['asset', 'expense']);

/** Types entering the net income (§4.13). */
export const INCOME_STATEMENT_TYPES = Object.freeze(['revenue', 'expense']);

/**
 * Derived `normal` field of an account: `debit` for assets and expenses, `credit` otherwise.
 * @param {string} type
 * @returns {'debit'|'credit'}
 */
export function normalSideOf(type) {
  return DEBIT_NORMAL_TYPES.includes(type) ? 'debit' : 'credit';
}

/**
 * Whether an account type belongs to the income statement (revenue or expense).
 * @param {string} type
 * @returns {boolean}
 */
export function isIncomeStatementType(type) {
  return INCOME_STATEMENT_TYPES.includes(type);
}
