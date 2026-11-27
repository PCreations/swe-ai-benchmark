/**
 * `ledger.create_entry` (§4.4).
 */
import { createDraftRecord } from '../domain/entry.mjs';
import { toEntryView } from '../format/entry-view.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { CREATE_ENTRY_SCHEMA } from '../validation/schemas/entry-schemas.mjs';
import { ensureLineAccountsActive, ensureLineAccountsExist } from './account-guards.mjs';
import { ensureDateOpen, ensureEntryIdFree } from './entry-guards.mjs';
import { ensureBalanced, postWithNextNumber } from './posting.mjs';

/**
 * Runs checks 2 to 6 in the documented order.
 * @param {OrganizationState} organization
 * @param {Record<string, any>} input parsed arguments
 */
export function checkNewEntry(organization, input) {
  ensureEntryIdFree(organization, input.entry_id);
  ensureLineAccountsExist(organization, input.lines);
  ensureDateOpen(organization, input.date);
  ensureLineAccountsActive(organization, input.lines);
  if (input.post) {
    ensureBalanced(input.lines);
  }
}

/**
 * Creates a draft, posted at once when `post` is true.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function createEntryService(store, args, request) {
  const input = parseArguments(args, CREATE_ENTRY_SCHEMA);
  checkNewEntry(store.read(input.org), input);
  const organization = store.write(input.org);
  const entry = createDraftRecord(
    { entryId: input.entry_id, date: input.date, memo: input.memo, lines: input.lines },
    request.at,
  );
  if (input.post) {
    postWithNextNumber(organization, entry, request.at);
  }
  organization.entries.set(entry.entry_id, entry);
  return { ok: true, entry: toEntryView(entry) };
}
