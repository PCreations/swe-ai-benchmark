/**
 * `ledger.get_entry` (§4.9).
 */
import { toEntryView } from '../format/entry-view.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { ENTRY_REFERENCE_SCHEMA } from '../validation/schemas/entry-schemas.mjs';
import { requireEntry } from './entry-guards.mjs';

/**
 * Reads one entry, draft or posted.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function getEntryService(store, args) {
  const input = parseArguments(args, ENTRY_REFERENCE_SCHEMA);
  const entry = requireEntry(store.read(input.org), input.entry_id);
  return { ok: true, entry: toEntryView(entry) };
}
