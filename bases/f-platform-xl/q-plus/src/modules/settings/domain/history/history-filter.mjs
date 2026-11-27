/**
 * Filters of `settings.history` (§7.10): a conjunction of equalities.
 * `scope_id` never matches an entry whose `scope_id` is `null`.
 *
 * @typedef {{ kind?: string, key?: string, scope?: string, scope_id?: string, actor?: string }} HistoryFilter
 */

/** Filterable fields, in documentation order. */
export const HISTORY_FILTER_FIELDS = Object.freeze(['kind', 'key', 'scope', 'scope_id', 'actor']);

/**
 * Extracts the filter fields present in validated arguments.
 * @param {Record<string, unknown>} args
 * @returns {HistoryFilter}
 */
export function historyFilterFrom(args) {
  const filter = {};
  for (const field of HISTORY_FILTER_FIELDS) {
    if (args[field] !== undefined) filter[field] = args[field];
  }
  return filter;
}

/**
 * @param {HistoryEntry} entry
 * @param {HistoryFilter} filter
 * @returns {boolean}
 */
export function entryMatchesFilter(entry, filter) {
  return Object.entries(filter).every(([field, expected]) => entry[field] === expected);
}

/**
 * Tells whether an entry is strictly older than a decimal cursor.
 * @param {HistoryEntry} entry
 * @param {number|undefined} cursorSeq
 * @returns {boolean}
 */
export function entryBeforeCursor(entry, cursorSeq) {
  return cursorSeq === undefined || entry.seq < cursorSeq;
}
