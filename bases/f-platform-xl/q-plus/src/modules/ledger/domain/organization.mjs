/**
 * State of one organisation (§3.3): accounts, entries, numbering and period lock.
 * Accounts and entries are kept in `Map`s so that any identifier (even `__proto__`) is safe.
 */
import { FIRST_ENTRY_NUMBER } from './limits.mjs';
import { compareCodePoints } from './compare.mjs';
import { isDraftEntry, isPostedEntry } from './entry.mjs';

/**
 * @typedef {object} OrganizationState
 * @property {Map<string, AccountRecord>} accounts by code
 * @property {Map<string, EntryRecord>} entries by entry id
 * @property {number} nextNumber
 * @property {string|null} closedThrough
 */

/**
 * A fresh, empty organisation: no account, no entry, no closed period, next number 1.
 * @returns {OrganizationState}
 */
export function createOrganizationState() {
  return {
    accounts: new Map(),
    entries: new Map(),
    nextNumber: FIRST_ENTRY_NUMBER,
    closedThrough: null,
  };
}

/**
 * Accounts sorted by code (code point order).
 * @param {OrganizationState} organization
 * @returns {AccountRecord[]}
 */
export function accountsByCode(organization) {
  return [...organization.accounts.values()].sort((a, b) => compareCodePoints(a.code, b.code));
}

/**
 * All entries, in insertion order.
 * @param {OrganizationState} organization
 * @returns {EntryRecord[]}
 */
export function allEntries(organization) {
  return [...organization.entries.values()];
}

/**
 * Posted entries only, in insertion order.
 * @param {OrganizationState} organization
 * @returns {EntryRecord[]}
 */
export function postedEntriesOf(organization) {
  return allEntries(organization).filter((entry) => isPostedEntry(entry));
}

/**
 * Draft entries only, in insertion order.
 * @param {OrganizationState} organization
 * @returns {EntryRecord[]}
 */
export function draftEntriesOf(organization) {
  return allEntries(organization).filter((entry) => isDraftEntry(entry));
}

/**
 * Takes the next validation number and advances the counter (§3.4-3).
 * @param {OrganizationState} organization mutated in place
 * @returns {number}
 */
export function takeNextNumber(organization) {
  const number = organization.nextNumber;
  organization.nextNumber = number + 1;
  return number;
}
