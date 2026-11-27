/**
 * Unicode helpers: every length and every comparison of the module is
 * expressed in code points, never in UTF-16 units nor through a collation.
 */

/**
 * Normalises a string to NFC (canonical composition).
 * @param {string} text
 * @returns {string}
 */
export function toNfc(text) {
  return text.normalize('NFC');
}

/**
 * Counts the Unicode code points of a string.
 * @param {string} text
 * @returns {number}
 */
export function codePointCount(text) {
  let count = 0;
  for (const _codePoint of text) count += 1;
  return count;
}

/**
 * Compares two strings code point by code point.
 * @param {string} left
 * @param {string} right
 * @returns {number} negative, zero or positive
 */
export function compareCodePoints(left, right) {
  const a = Array.from(left);
  const b = Array.from(right);
  const shared = Math.min(a.length, b.length);
  for (let index = 0; index < shared; index += 1) {
    const delta = a[index].codePointAt(0) - b[index].codePointAt(0);
    if (delta !== 0) return delta < 0 ? -1 : 1;
  }
  return Math.sign(a.length - b.length);
}

/**
 * Tells whether `text` starts with `prefix` (exact code point comparison).
 * @param {string} text
 * @param {string} prefix
 * @returns {boolean}
 */
export function startsWithPrefix(text, prefix) {
  return text.startsWith(prefix);
}

/**
 * Returns a sorted copy of a list of strings, by code points.
 * @param {readonly string[]} values
 * @returns {string[]}
 */
export function sortByCodePoints(values) {
  return [...values].sort(compareCodePoints);
}
