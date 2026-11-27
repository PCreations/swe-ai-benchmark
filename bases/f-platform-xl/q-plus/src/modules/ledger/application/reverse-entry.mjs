/**
 * `ledger.reverse_entry` (§4.8).
 */
import { createReversalDraft, linkReversal } from '../domain/entry.mjs';
import { toEntrySummary, toEntryView } from '../format/entry-view.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { REVERSE_ENTRY_SCHEMA } from '../validation/schemas/entry-schemas.mjs';
import { postWithNextNumber } from './posting.mjs';
import { planReversal } from './reversal-checks.mjs';

/**
 * Creates the posted reversal of a posted entry and links both entries.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function reverseEntryService(store, args, request) {
  const input = parseArguments(args, REVERSE_ENTRY_SCHEMA);
  const organization = store.read(input.org);
  const plan = planReversal(organization, input, request.at);
  const reversal = createReversalDraft(
    plan.original,
    { reversalId: plan.reversalId, date: plan.date, memo: plan.memo },
    request.at,
  );
  postWithNextNumber(organization, reversal, request.at);
  organization.entries.set(reversal.entry_id, reversal);
  linkReversal(plan.original, reversal.entry_id, request.at);
  return { ok: true, entry: toEntryView(reversal), original: toEntrySummary(plan.original) };
}
