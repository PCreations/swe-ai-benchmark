/**
 * Argument schemas of the journal entry operations (§4.4 to §4.10).
 */
import { requireAnyOf } from '../arg-parser.mjs';
import { entryCursorRule } from '../cursor-rules.mjs';
import { linesRule } from '../line-rules.mjs';
import { accountCodeRule, booleanRule, dateRule, entryIdRule, enumRule, integerRule, orgRule, textRule } from '../rules.mjs';

/** Rule of an entry memo: 0 to 140 code points. */
const memoRule = textRule(0, 140);

/** Statuses of an entry, used as a filter by `list_entries`. */
export const ENTRY_STATUSES = Object.freeze(['draft', 'posted']);

/** Default page size of `list_entries`. */
export const DEFAULT_ENTRY_PAGE_SIZE = 20;

/** Largest page size of `list_entries`. */
export const MAX_ENTRY_PAGE_SIZE = 100;

/** `ledger.create_entry`. */
export const CREATE_ENTRY_SCHEMA = Object.freeze({
  required: { org: orgRule, entry_id: entryIdRule, date: dateRule, lines: linesRule },
  optional: { memo: memoRule, post: booleanRule },
  defaults: { memo: '', post: false },
});

/** `ledger.update_entry`: at least one of `date`, `memo`, `lines`. */
export const UPDATE_ENTRY_SCHEMA = Object.freeze({
  required: { org: orgRule, entry_id: entryIdRule },
  optional: { date: dateRule, memo: memoRule, lines: linesRule },
  refine: requireAnyOf(['date', 'memo', 'lines']),
});

/** `ledger.post_entry`, `ledger.delete_entry`, `ledger.get_entry`. */
export const ENTRY_REFERENCE_SCHEMA = Object.freeze({
  required: { org: orgRule, entry_id: entryIdRule },
});

/** `ledger.reverse_entry`: defaults of `date` and `memo` depend on the request (service). */
export const REVERSE_ENTRY_SCHEMA = Object.freeze({
  required: { org: orgRule, entry_id: entryIdRule, reversal_id: entryIdRule },
  optional: { date: dateRule, memo: memoRule },
});

/** `ledger.list_entries`. */
export const LIST_ENTRIES_SCHEMA = Object.freeze({
  required: { org: orgRule },
  optional: {
    status: enumRule(ENTRY_STATUSES),
    from: dateRule,
    to: dateRule,
    account: accountCodeRule,
    limit: integerRule(1, MAX_ENTRY_PAGE_SIZE),
    cursor: entryCursorRule,
  },
  defaults: { limit: DEFAULT_ENTRY_PAGE_SIZE },
});
