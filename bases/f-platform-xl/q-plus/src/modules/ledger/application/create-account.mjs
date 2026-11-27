/**
 * `ledger.create_account` (§4.1).
 */
import { createAccountRecord } from '../domain/account.mjs';
import { toAccountView } from '../format/account-view.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { CREATE_ACCOUNT_SCHEMA } from '../validation/schemas/account-schemas.mjs';
import { ensureAccountCapacity, ensureAccountCodeFree } from './account-guards.mjs';

/**
 * Creates an active account with a zero balance.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function createAccountService(store, args, request) {
  const input = parseArguments(args, CREATE_ACCOUNT_SCHEMA);
  const current = store.read(input.org);
  ensureAccountCodeFree(current, input.code);
  ensureAccountCapacity(current);
  const account = createAccountRecord(input, request.at);
  store.write(input.org).accounts.set(account.code, account);
  return { ok: true, account: toAccountView(account, 0) };
}
