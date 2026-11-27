/**
 * Checks of `ledger.reverse_entry` (§4.8), in the documented order.
 */
import { conflict, failedPrecondition, outOfRange } from '../errors/ledger-error.mjs';
import { isDraftEntry } from '../domain/entry.mjs';
import { REVERSAL_MEMO_PREFIX } from '../domain/limits.mjs';
import { dateOfInstant } from '../domain/periods.mjs';
import { ensureLineAccountsActive } from './account-guards.mjs';
import { ensureDateOpen, ensureEntryIdFree, requireEntry } from './entry-guards.mjs';

/**
 * @typedef {object} ReversalPlan
 * @property {EntryRecord} original
 * @property {string} reversalId
 * @property {string} date
 * @property {string} memo
 */

/**
 * Applies the request-dependent defaults of `date` and `memo`.
 * @param {Record<string, any>} input parsed arguments
 * @param {string} at request instant
 * @returns {{date: string, memo: string}}
 */
export function reversalDefaults(input, at) {
  return {
    date: input.date ?? dateOfInstant(at),
    memo: input.memo ?? `${REVERSAL_MEMO_PREFIX}${input.entry_id}`,
  };
}

/**
 * Checks 4 to 6: only a posted, non reversal, not yet reversed entry can be reversed.
 * @param {EntryRecord} original
 */
export function ensureReversible(original) {
  if (isDraftEntry(original)) {
    throw failedPrecondition('a draft cannot be reversed');
  }
  if (original.reverses !== null) {
    throw failedPrecondition('a reversal cannot be reversed');
  }
  if (original.reversed_by !== null) {
    throw conflict('entry is already reversed');
  }
}

/**
 * Check 7: the reversal cannot be dated before the original.
 * @param {EntryRecord} original
 * @param {string} date
 */
export function ensureReversalNotEarlier(original, date) {
  if (date < original.date) {
    throw outOfRange('reversal date is before the original date');
  }
}

/**
 * Runs checks 2 to 9 and returns what the reversal needs.
 * @param {OrganizationState} organization
 * @param {Record<string, any>} input
 * @param {string} at
 * @returns {ReversalPlan}
 */
export function planReversal(organization, input, at) {
  const original = requireEntry(organization, input.entry_id);
  ensureEntryIdFree(organization, input.reversal_id);
  ensureReversible(original);
  const defaults = reversalDefaults(input, at);
  ensureReversalNotEarlier(original, defaults.date);
  ensureDateOpen(organization, defaults.date);
  ensureLineAccountsActive(organization, original.lines);
  return { original, reversalId: input.reversal_id, date: defaults.date, memo: defaults.memo };
}
