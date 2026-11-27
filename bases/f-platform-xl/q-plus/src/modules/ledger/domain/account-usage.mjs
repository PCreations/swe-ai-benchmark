/**
 * Questions about how accounts are used by entries (§4.2 checks, account balances).
 */
import { isDraftEntry, isPostedEntry } from './entry.mjs';
import { linesTouchAccount, signedAmountOf } from './entry-line.mjs';
import { allEntries } from './organization.mjs';

/**
 * Whether the account appears in a line of any entry, draft or posted.
 * @param {OrganizationState} organization
 * @param {string} code
 * @returns {boolean}
 */
export function isAccountReferenced(organization, code) {
  return allEntries(organization).some((entry) => linesTouchAccount(entry.lines, code));
}

/**
 * Whether a draft uses the account.
 * @param {OrganizationState} organization
 * @param {string} code
 * @returns {boolean}
 */
export function isAccountUsedByDraft(organization, code) {
  return allEntries(organization).some(
    (entry) => isDraftEntry(entry) && linesTouchAccount(entry.lines, code),
  );
}

/**
 * Balances of every account over all posted lines, all dates (§3.1 « vue compte »).
 * @param {OrganizationState} organization
 * @returns {Map<string, number>} balance by account code (absent means 0)
 */
export function postedBalancesByAccount(organization) {
  const balances = new Map();
  for (const entry of allEntries(organization)) {
    if (!isPostedEntry(entry)) {
      continue;
    }
    for (const line of entry.lines) {
      balances.set(line.account, (balances.get(line.account) ?? 0) + signedAmountOf(line));
    }
  }
  return balances;
}

/**
 * Balance of one account over all posted lines.
 * @param {OrganizationState} organization
 * @param {string} code
 * @returns {number}
 */
export function postedBalanceOf(organization, code) {
  return postedBalancesByAccount(organization).get(code) ?? 0;
}
