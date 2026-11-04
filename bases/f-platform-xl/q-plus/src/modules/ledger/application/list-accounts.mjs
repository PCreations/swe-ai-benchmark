/**
 * `ledger.list_accounts` (§4.3).
 */
import { postedBalancesByAccount } from '../domain/account-usage.mjs';
import { accountsByCode } from '../domain/organization.mjs';
import { toAccountView } from '../format/account-view.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { LIST_ACCOUNTS_SCHEMA } from '../validation/schemas/account-schemas.mjs';

/**
 * Whether an account passes the `type` and `status` filters.
 * @param {AccountRecord} account
 * @param {{type?: string, status: string}} filters
 * @returns {boolean}
 */
export function accountMatchesFilters(account, filters) {
  const typeMatches = filters.type === undefined || account.type === filters.type;
  const statusMatches = filters.status === 'all' || account.status === filters.status;
  return typeMatches && statusMatches;
}

/**
 * Lists filtered accounts sorted by code.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function listAccountsService(store, args) {
  const input = parseArguments(args, LIST_ACCOUNTS_SCHEMA);
  const organization = store.read(input.org);
  const balances = postedBalancesByAccount(organization);
  const accounts = accountsByCode(organization)
    .filter((account) => accountMatchesFilters(account, input))
    .map((account) => toAccountView(account, balances.get(account.code) ?? 0));
  return { ok: true, accounts };
}
