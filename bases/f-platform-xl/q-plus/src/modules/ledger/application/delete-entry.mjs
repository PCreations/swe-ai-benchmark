/**
 * `ledger.delete_entry` (§4.7).
 */
import { failedPrecondition } from '../errors/ledger-error.mjs';
import { isPostedEntry } from '../domain/entry.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { ENTRY_REFERENCE_SCHEMA } from '../validation/schemas/entry-schemas.mjs';
import { requireEntry } from './entry-guards.mjs';

/**
 * Deletes a draft; its identifier becomes free again.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function deleteEntryService(store, args) {
  const input = parseArguments(args, ENTRY_REFERENCE_SCHEMA);
  const organization = store.read(input.org);
  const entry = requireEntry(organization, input.entry_id);
  if (isPostedEntry(entry)) {
    throw failedPrecondition(`entry ${entry.entry_id} is posted`);
  }
  organization.entries.delete(entry.entry_id);
  return { ok: true, entry_id: entry.entry_id, deleted: true };
}
