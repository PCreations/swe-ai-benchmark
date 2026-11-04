/**
 * Cursor pagination (doc §2.6).
 *
 * The cursor designates the last element of the previous page. Its current sort key is compared
 * with the list, and the page starts at the first element strictly greater — so a page is well
 * defined even when the cursor element no longer passes the filters.
 */

/**
 * @template T
 * @typedef {object} PageRequest
 * @property {T[]} items the filtered list, already sorted by `compare`
 * @property {(a: T, b: T) => number} compare the total order of the listing
 * @property {T | undefined} cursorItem the element designated by the cursor, if any
 * @property {number} limit maximum page size
 * @property {(item: T) => string} cursorOf the cursor designating an element
 */

/**
 * @template T
 * @typedef {{ page: T[], nextCursor: string | null, total: number }} PageResult
 */

/**
 * Index of the first element strictly after the cursor element.
 * @template T
 * @param {T[]} items
 * @param {(a: T, b: T) => number} compare
 * @param {T} cursorItem
 * @returns {number}
 */
export function indexAfterCursor(items, compare, cursorItem) {
  const index = items.findIndex((item) => compare(item, cursorItem) > 0);
  return index === -1 ? items.length : index;
}

/**
 * Cuts one page out of a sorted list.
 * @template T
 * @param {PageRequest<T>} request
 * @returns {PageResult<T>}
 */
export function paginateSorted({ items, compare, cursorItem, limit, cursorOf }) {
  const start = cursorItem === undefined ? 0 : indexAfterCursor(items, compare, cursorItem);
  const page = items.slice(start, start + limit);
  const hasMore = start + limit < items.length;
  return {
    page,
    nextCursor: hasMore ? cursorOf(page[page.length - 1]) : null,
    total: items.length,
  };
}
