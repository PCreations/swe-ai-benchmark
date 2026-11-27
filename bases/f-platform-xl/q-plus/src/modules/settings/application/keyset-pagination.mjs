import { PAGE_LIMIT_BOUNDS } from '../validation/bounds.mjs';

/**
 * Keyset pagination shared by the listings: the caller passes the items
 * already filtered, positioned after the cursor and sorted; this helper
 * cuts the page and computes `next_cursor`.
 */

/**
 * @template T
 * @param {readonly T[]} items filtered and sorted items after the cursor
 * @param {number|undefined} limit validated limit, default 20
 * @param {(item: T) => string} cursorOf key of an item, as a cursor string
 * @returns {{ page: T[], nextCursor: string|null }}
 */
export function paginateByKey(items, limit, cursorOf) {
  const size = limit ?? PAGE_LIMIT_BOUNDS.fallback;
  const page = items.slice(0, size);
  const hasMore = items.length > page.length;
  return { page, nextCursor: hasMore ? cursorOf(page[page.length - 1]) : null };
}
