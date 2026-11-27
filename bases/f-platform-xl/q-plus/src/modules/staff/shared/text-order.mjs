/**
 * Locale-independent ordering: strings compare by Unicode code points.
 */

/**
 * @param {string} left
 * @param {string} right
 * @returns {number} negative, zero or positive
 */
export function compareByCodePoints(left, right) {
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
 * A new array sorted by the code points of a key.
 * @template T
 * @param {T[]} items
 * @param {(item: T) => string} keyOf
 * @returns {T[]}
 */
export function sortedByKey(items, keyOf) {
  return [...items].sort((x, y) => compareByCodePoints(keyOf(x), keyOf(y)));
}

/**
 * Removes duplicates and sorts by code points.
 * @param {string[]} values
 * @returns {string[]}
 */
export function dedupeAndSort(values) {
  return sortedByKey([...new Set(values)], (value) => value);
}
