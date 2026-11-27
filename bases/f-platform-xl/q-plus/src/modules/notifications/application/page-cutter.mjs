import { LIMITS } from '../validation/lexical-rules.mjs';

/**
 * Keyset pagination (§2.4): the caller passes the items matching the
 * filters, after the cursor, in order; the page holds the first `limit`
 * ones and `next_cursor` is the key of its last item when more remain.
 */

/**
 * @template T
 * @param {readonly T[]} items
 * @param {number|undefined} limit
 * @param {(item: T) => string} keyOf
 * @returns {{ items: T[], next_cursor: string|null }}
 */
export function cutPage(items, limit, keyOf) {
  const page = items.slice(0, limit ?? LIMITS.pageDefault);
  const more = items.length > page.length;
  return { items: page, next_cursor: more ? keyOf(page[page.length - 1]) : null };
}
