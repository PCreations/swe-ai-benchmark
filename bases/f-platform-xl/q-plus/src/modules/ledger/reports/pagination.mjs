/**
 * Keyset pagination shared by `list_entries` and `account_ledger`: a page starts at the first
 * item strictly after the cursor key and holds at most `limit` items; the next cursor is the key
 * of the last item of the page when at least one item follows it.
 */

/**
 * @template T
 * @typedef {object} Page
 * @property {T[]} items
 * @property {string|null} nextCursor
 */

/**
 * Index of the first item strictly after the cursor (items are sorted).
 * @template T
 * @param {T[]} items
 * @param {((item: T) => boolean)|null} isAfterCursor null when no cursor was given
 * @returns {number}
 */
export function firstIndexAfterCursor(items, isAfterCursor) {
  if (isAfterCursor === null) {
    return 0;
  }
  const index = items.findIndex((item) => isAfterCursor(item));
  return index === -1 ? items.length : index;
}

/**
 * Cuts one page out of sorted items.
 * @template T
 * @param {T[]} items sorted items
 * @param {{isAfterCursor: ((item: T) => boolean)|null, limit: number, keyOf: (item: T) => string}} options
 * @returns {Page<T>}
 */
export function paginateSorted(items, options) {
  const start = firstIndexAfterCursor(items, options.isAfterCursor);
  const end = start + options.limit;
  const pageItems = items.slice(start, end);
  const hasMore = end < items.length && pageItems.length > 0;
  return {
    items: pageItems,
    nextCursor: hasMore ? options.keyOf(pageItems[pageItems.length - 1]) : null,
  };
}
