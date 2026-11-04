/**
 * Validation of entries (§3.4-3): numbering and posting stamps.
 */
import { failedPrecondition } from '../errors/ledger-error.mjs';
import { markEntryPosted } from '../domain/entry.mjs';
import { areLinesBalanced } from '../domain/entry-totals.mjs';
import { takeNextNumber } from '../domain/organization.mjs';

/**
 * Throws `FAILED_PRECONDITION` when the lines are not balanced.
 * @param {Array<{side: string, amount: number}>} lines
 */
export function ensureBalanced(lines) {
  if (!areLinesBalanced(lines)) {
    throw failedPrecondition('entry is not balanced');
  }
}

/**
 * Posts an entry with the next number of its organisation.
 * @param {OrganizationState} organization mutated
 * @param {EntryRecord} entry mutated
 * @param {string} at
 */
export function postWithNextNumber(organization, entry, at) {
  markEntryPosted(entry, takeNextNumber(organization), at);
}
