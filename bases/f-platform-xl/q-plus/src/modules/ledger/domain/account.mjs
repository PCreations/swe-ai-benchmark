/**
 * Account records (§3.1). A record holds the stored fields only; `normal` and `balance` are
 * derived when rendering (see `format/account-view.mjs`).
 */
import { ACTIVE_STATUS, ARCHIVED_STATUS } from './account-types.mjs';

/**
 * @typedef {object} AccountRecord
 * @property {string} code
 * @property {string} name
 * @property {string} type
 * @property {string} status
 * @property {string} created_at
 * @property {string} updated_at
 */

/** Fields that `update_account` may change. */
export const MUTABLE_ACCOUNT_FIELDS = Object.freeze(['name', 'type', 'status']);

/**
 * Builds a new active account.
 * @param {{code: string, name: string, type: string}} input
 * @param {string} at creation instant
 * @returns {AccountRecord}
 */
export function createAccountRecord(input, at) {
  return {
    code: input.code,
    name: input.name,
    type: input.type,
    status: ACTIVE_STATUS,
    created_at: at,
    updated_at: at,
  };
}

/**
 * @param {AccountRecord} account
 * @returns {boolean}
 */
export function isArchivedAccount(account) {
  return account.status === ARCHIVED_STATUS;
}

/**
 * Lists the fields of `changes` whose value differs from the account.
 * @param {AccountRecord} account
 * @param {Partial<Pick<AccountRecord, 'name'|'type'|'status'>>} changes
 * @returns {string[]}
 */
export function changedAccountFields(account, changes) {
  return MUTABLE_ACCOUNT_FIELDS.filter(
    (field) => changes[field] !== undefined && changes[field] !== account[field],
  );
}

/**
 * Applies the effective changes; touches `updated_at` only when something changes.
 * @param {AccountRecord} account mutated in place
 * @param {Partial<Pick<AccountRecord, 'name'|'type'|'status'>>} changes
 * @param {string} at
 * @returns {boolean} whether a value really changed
 */
export function applyAccountChanges(account, changes, at) {
  const fields = changedAccountFields(account, changes);
  for (const field of fields) {
    account[field] = changes[field];
  }
  if (fields.length > 0) {
    account.updated_at = at;
  }
  return fields.length > 0;
}

/**
 * Whether the request asks to archive an account that is currently active.
 * @param {AccountRecord} account
 * @param {{status?: string}} changes
 * @returns {boolean}
 */
export function isArchivingRequest(account, changes) {
  return changes.status === ARCHIVED_STATUS && account.status === ACTIVE_STATUS;
}
