/**
 * `ledger.update_entry` (§4.5).
 */
import { failedPrecondition } from '../errors/ledger-error.mjs';
import { applyDraftChanges, isDraftEntry } from '../domain/entry.mjs';
import { toEntryView } from '../format/entry-view.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { UPDATE_ENTRY_SCHEMA } from '../validation/schemas/entry-schemas.mjs';
import { ensureLineAccountsActive, ensureLineAccountsExist } from './account-guards.mjs';
import { ensureDateOpen, requireEntry } from './entry-guards.mjs';

/**
 * Throws `FAILED_PRECONDITION` unless the entry is a draft.
 * @param {EntryRecord} entry
 */
export function ensureDraft(entry) {
  if (!isDraftEntry(entry)) {
    throw failedPrecondition(`entry ${entry.entry_id} is posted`);
  }
}

/**
 * Runs checks 4 to 6 on the provided fields.
 * @param {OrganizationState} organization
 * @param {Record<string, any>} input
 */
export function checkDraftChanges(organization, input) {
  if (input.lines !== undefined) {
    ensureLineAccountsExist(organization, input.lines);
  }
  if (input.date !== undefined) {
    ensureDateOpen(organization, input.date);
  }
  if (input.lines !== undefined) {
    ensureLineAccountsActive(organization, input.lines);
  }
}

/**
 * Replaces the provided fields of a draft; balance is not required.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function updateEntryService(store, args, request) {
  const input = parseArguments(args, UPDATE_ENTRY_SCHEMA);
  const organization = store.read(input.org);
  const entry = requireEntry(organization, input.entry_id);
  ensureDraft(entry);
  checkDraftChanges(organization, input);
  applyDraftChanges(entry, { date: input.date, memo: input.memo, lines: input.lines }, request.at);
  return { ok: true, entry: toEntryView(entry) };
}
