/**
 * `ledger.list_entries` (§4.10).
 */
import { chainComparators, compareCodePoints } from '../domain/compare.mjs';
import { linesTouchAccount } from '../domain/entry-line.mjs';
import { allEntries } from '../domain/organization.mjs';
import { toEntrySummary } from '../format/entry-view.mjs';
import { paginateSorted } from '../reports/pagination.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { formatEntryCursor } from '../validation/cursor-rules.mjs';
import { LIST_ENTRIES_SCHEMA } from '../validation/schemas/entry-schemas.mjs';
import { ensureOrderedBounds } from './entry-guards.mjs';

/** List order: date, then entry id (code points). */
export const compareListedEntries = chainComparators(
  (a, b) => compareCodePoints(a.date, b.date),
  (a, b) => compareCodePoints(a.entry_id, b.entry_id),
);

/**
 * Whether an entry passes every provided filter.
 * @param {EntryRecord} entry
 * @param {Record<string, any>} filters
 * @returns {boolean}
 */
export function entryMatchesFilters(entry, filters) {
  return (filters.status === undefined || entry.status === filters.status)
    && (filters.from === undefined || entry.date >= filters.from)
    && (filters.to === undefined || entry.date <= filters.to)
    && (filters.account === undefined || linesTouchAccount(entry.lines, filters.account));
}

/**
 * Predicate « strictly after the cursor key », or null without a cursor.
 * @param {{date: string, entryId: string}|undefined} cursor
 * @returns {((entry: object) => boolean)|null}
 */
export function entryCursorPredicate(cursor) {
  if (cursor === undefined) {
    return null;
  }
  const key = { date: cursor.date, entry_id: cursor.entryId };
  return (entry) => compareListedEntries(entry, key) > 0;
}

/**
 * Lists entry summaries, filtered, sorted and paginated.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function listEntriesService(store, args) {
  const input = parseArguments(args, LIST_ENTRIES_SCHEMA);
  if (input.from !== undefined && input.to !== undefined) {
    ensureOrderedBounds(input.from, input.to);
  }
  const sorted = allEntries(store.read(input.org))
    .filter((entry) => entryMatchesFilters(entry, input))
    .sort(compareListedEntries);
  const page = paginateSorted(sorted, {
    isAfterCursor: entryCursorPredicate(input.cursor),
    limit: input.limit,
    keyOf: (entry) => formatEntryCursor(entry.date, entry.entry_id),
  });
  return { ok: true, entries: page.items.map((entry) => toEntrySummary(entry)), next_cursor: page.nextCursor };
}
