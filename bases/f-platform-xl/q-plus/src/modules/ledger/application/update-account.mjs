/**
 * `ledger.update_account` (§4.2).
 */
import { failedPrecondition } from '../errors/ledger-error.mjs';
import { applyAccountChanges, isArchivingRequest } from '../domain/account.mjs';
import { isAccountReferenced, isAccountUsedByDraft, postedBalanceOf } from '../domain/account-usage.mjs';
import { toAccountView } from '../format/account-view.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { UPDATE_ACCOUNT_SCHEMA } from '../validation/schemas/account-schemas.mjs';
import { requireAccount } from './account-guards.mjs';

/**
 * Check 3: the type of an account used by any entry cannot change.
 * @param {OrganizationState} organization
 * @param {AccountRecord} account
 * @param {{type?: string}} changes
 */
export function ensureTypeChangeAllowed(organization, account, changes) {
  const changesType = changes.type !== undefined && changes.type !== account.type;
  if (changesType && isAccountReferenced(organization, account.code)) {
    throw failedPrecondition('account type is locked by its entries');
  }
}

/**
 * Checks 4 and 5: archiving needs no draft on the account and a zero posted balance.
 * @param {OrganizationState} organization
 * @param {AccountRecord} account
 * @param {{status?: string}} changes
 */
export function ensureArchivingAllowed(organization, account, changes) {
  if (!isArchivingRequest(account, changes)) {
    return;
  }
  if (isAccountUsedByDraft(organization, account.code)) {
    throw failedPrecondition('a draft uses the account');
  }
  if (postedBalanceOf(organization, account.code) !== 0) {
    throw failedPrecondition('account balance is not zero');
  }
}

/**
 * Applies the provided fields; `updated_at` moves only on an effective change.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function updateAccountService(store, args, request) {
  const input = parseArguments(args, UPDATE_ACCOUNT_SCHEMA);
  const organization = store.read(input.org);
  const account = requireAccount(organization, input.code);
  const changes = { name: input.name, type: input.type, status: input.status };
  ensureTypeChangeAllowed(organization, account, changes);
  ensureArchivingAllowed(organization, account, changes);
  const changed = applyAccountChanges(account, changes, request.at);
  const balance = postedBalanceOf(organization, account.code);
  return { ok: true, changed, account: toAccountView(account, balance) };
}
