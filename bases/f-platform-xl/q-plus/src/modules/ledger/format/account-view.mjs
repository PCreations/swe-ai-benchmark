/**
 * Rendered views of accounts (§3.1 « vue compte », §6 `accounts`).
 */
import { normalSideOf } from '../domain/account-types.mjs';

/**
 * Account view with its posted balance, fields in documented order.
 * @param {AccountRecord} account
 * @param {number} balance posted balance, all dates
 * @returns {object}
 */
export function toAccountView(account, balance) {
  return {
    code: account.code,
    name: account.name,
    type: account.type,
    normal: normalSideOf(account.type),
    status: account.status,
    balance,
    created_at: account.created_at,
    updated_at: account.updated_at,
  };
}

/**
 * Account descriptor for the read API: `{ code, name, type, normal, status }`.
 * @param {AccountRecord} account
 * @returns {object}
 */
export function toAccountDescriptor(account) {
  return {
    code: account.code,
    name: account.name,
    type: account.type,
    normal: normalSideOf(account.type),
    status: account.status,
  };
}
