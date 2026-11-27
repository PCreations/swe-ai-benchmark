/**
 * Business checks about accounts, each throwing the documented error.
 */
import { alreadyExists, failedPrecondition, notFound, resourceExhausted } from '../errors/ledger-error.mjs';
import { isArchivedAccount } from '../domain/account.mjs';
import { MAX_ACCOUNTS_PER_ORG } from '../domain/limits.mjs';

/**
 * Returns the account or throws `NOT_FOUND`.
 * @param {OrganizationState} organization
 * @param {string} code
 * @returns {AccountRecord}
 */
export function requireAccount(organization, code) {
  const account = organization.accounts.get(code);
  if (account === undefined) {
    throw notFound(`account ${code}`);
  }
  return account;
}

/**
 * Throws `ALREADY_EXISTS` when the code is taken (active or archived).
 * @param {OrganizationState} organization
 * @param {string} code
 */
export function ensureAccountCodeFree(organization, code) {
  if (organization.accounts.has(code)) {
    throw alreadyExists(`account ${code}`);
  }
}

/**
 * Throws `RESOURCE_EXHAUSTED` when the organisation already has 500 accounts.
 * @param {OrganizationState} organization
 */
export function ensureAccountCapacity(organization) {
  if (organization.accounts.size >= MAX_ACCOUNTS_PER_ORG) {
    throw resourceExhausted('too many accounts');
  }
}

/**
 * Throws `NOT_FOUND` when a line targets an unknown account.
 * @param {OrganizationState} organization
 * @param {Array<{account: string}>} lines
 */
export function ensureLineAccountsExist(organization, lines) {
  for (const line of lines) {
    requireAccount(organization, line.account);
  }
}

/**
 * Throws `FAILED_PRECONDITION` when a line targets an archived account.
 * @param {OrganizationState} organization
 * @param {Array<{account: string}>} lines
 */
export function ensureLineAccountsActive(organization, lines) {
  for (const line of lines) {
    if (isArchivedAccount(requireAccount(organization, line.account))) {
      throw failedPrecondition(`account ${line.account} is archived`);
    }
  }
}
