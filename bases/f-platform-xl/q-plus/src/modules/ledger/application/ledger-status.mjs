/**
 * `ledger.status` (§4.16).
 */
import { isArchivedAccount } from '../domain/account.mjs';
import { isDraftEntry } from '../domain/entry.mjs';
import { allEntries } from '../domain/organization.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { STATUS_SCHEMA } from '../validation/schemas/period-schemas.mjs';

/**
 * Counts accounts by status.
 * @param {OrganizationState} organization
 * @returns {{active: number, archived: number}}
 */
export function countAccountsByStatus(organization) {
  const archived = [...organization.accounts.values()].filter((account) => isArchivedAccount(account)).length;
  return { active: organization.accounts.size - archived, archived };
}

/**
 * Counts entries by status.
 * @param {OrganizationState} organization
 * @returns {{draft: number, posted: number}}
 */
export function countEntriesByStatus(organization) {
  const entries = allEntries(organization);
  const draft = entries.filter((entry) => isDraftEntry(entry)).length;
  return { draft, posted: entries.length - draft };
}

/**
 * Summary of an organisation.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function ledgerStatusService(store, args) {
  const input = parseArguments(args, STATUS_SCHEMA);
  const organization = store.read(input.org);
  return {
    ok: true,
    org: input.org,
    closed_through: organization.closedThrough,
    accounts: countAccountsByStatus(organization),
    entries: countEntriesByStatus(organization),
    next_number: organization.nextNumber,
  };
}
