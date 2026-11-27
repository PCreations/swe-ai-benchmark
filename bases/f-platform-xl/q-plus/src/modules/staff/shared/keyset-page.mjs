/**
 * Keyset pagination shared by list operations: items strictly after the
 * cursor (which need not exist), filters applied, `limit` first items kept,
 * `next_cursor` set only when at least one more retained item follows.
 */

import { compareByCodePoints } from './text-order.mjs';

/**
 * @template T
 * @typedef {object} KeysetPage
 * @property {T[]} items
 * @property {string | null} nextCursor
 */

/**
 * @template T
 * @param {T[]} sortedItems items sorted by key code points
 * @param {object} options
 * @param {(item: T) => string} options.keyOf
 * @param {string | undefined} options.cursor
 * @param {number} options.limit
 * @param {(item: T) => boolean} [options.filter]
 * @returns {KeysetPage<T>}
 */
export function keysetPage(sortedItems, { keyOf, cursor, limit, filter = () => true }) {
  const retained = sortedItems.filter(
    (item) => (cursor === undefined || compareByCodePoints(keyOf(item), cursor) > 0) && filter(item),
  );
  const items = retained.slice(0, limit);
  const nextCursor = retained.length > items.length ? keyOf(items[items.length - 1]) : null;
  return { items, nextCursor };
}
