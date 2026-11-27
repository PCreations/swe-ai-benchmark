/**
 * `ledger.post_entry` (§4.6).
 */
import { conflict } from '../errors/ledger-error.mjs';
import { isPostedEntry } from '../domain/entry.mjs';
import { toEntryView } from '../format/entry-view.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { ENTRY_REFERENCE_SCHEMA } from '../validation/schemas/entry-schemas.mjs';
import { requireEntry } from './entry-guards.mjs';
import { ensureBalanced, postWithNextNumber } from './posting.mjs';

/**
 * Posts a balanced draft with the next number.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function postEntryService(store, args, request) {
  const input = parseArguments(args, ENTRY_REFERENCE_SCHEMA);
  const organization = store.read(input.org);
  const entry = requireEntry(organization, input.entry_id);
  if (isPostedEntry(entry)) {
    throw conflict(`entry ${entry.entry_id} is already posted`);
  }
  ensureBalanced(entry.lines);
  postWithNextNumber(organization, entry, request.at);
  return { ok: true, entry: toEntryView(entry) };
}
