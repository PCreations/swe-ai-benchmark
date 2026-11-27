/**
 * Locale-independent ordering helpers: strings are compared by Unicode code
 * points, never with locale-aware collation.
 */

/**
 * Compares two strings by code points.
 * @param {string} left
 * @param {string} right
 * @returns {number} negative, zero or positive
 */
export function compareCodePoints(left, right) {
  const a = Array.from(left);
  const b = Array.from(right);
  const length = Math.min(a.length, b.length);
  for (let index = 0; index < length; index += 1) {
    const delta = a[index].codePointAt(0) - b[index].codePointAt(0);
    if (delta !== 0) {
      return delta;
    }
  }
  return a.length - b.length;
}

/**
 * Returns a new array sorted by code points of the key extracted from each item.
 * @template T
 * @param {T[]} items
 * @param {(item: T) => string} keyOf
 * @returns {T[]}
 */
export function sortByTextKey(items, keyOf) {
  return [...items].sort((x, y) => compareCodePoints(keyOf(x), keyOf(y)));
}

/**
 * Removes duplicates and sorts by code points.
 * @param {string[]} values
 * @returns {string[]}
 */
export function uniqueSortedTexts(values) {
  return sortByTextKey([...new Set(values)], (value) => value);
}
