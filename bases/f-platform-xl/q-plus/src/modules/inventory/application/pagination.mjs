/**
 * Keyset pagination shared by the list operations (doc §5.6, §5.8).
 */

/**
 * @template T
 * @typedef {{ page: T[], nextCursor: string | null }} Page
 */

/**
 * Keeps the entries strictly after the cursor, takes the first `limit`, and
 * gives as next cursor the key of the last returned entry when at least one
 * entry remains after it.
 * @template T
 * @param {T[]} sorted entries already filtered and sorted
 * @param {object} options
 * @param {string | undefined} options.cursor
 * @param {number} options.limit
 * @param {(entry: T) => string} options.keyOf
 * @param {(key: string, cursor: string) => boolean} options.isAfter
 * @returns {Page<T>}
 */
export function paginateAfterCursor(sorted, { cursor, limit, keyOf, isAfter }) {
  const remaining = cursor === undefined ? sorted : sorted.filter((entry) => isAfter(keyOf(entry), cursor));
  const page = remaining.slice(0, limit);
  const hasMore = remaining.length > page.length;
  return {
    page,
    nextCursor: hasMore && page.length > 0 ? keyOf(page[page.length - 1]) : null,
  };
}
