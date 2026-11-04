/**
 * Locale-free comparisons (doc §2.3): strings compare by Unicode code points, numbers
 * numerically. Comparators return a negative number, zero or a positive number, like the
 * callbacks of `Array.prototype.sort`.
 */

/**
 * Compares two numbers.
 * @param {number} left
 * @param {number} right
 * @returns {-1 | 0 | 1}
 */
export function compareNumbers(left, right) {
  if (left < right) {
    return -1;
  }
  return left > right ? 1 : 0;
}

/** Width, in UTF-16 code units, of the code point found at some position. */
function codeUnitWidth(codePoint) {
  return codePoint > 0xffff ? 2 : 1;
}

/**
 * Compares two strings code point by code point, without any locale.
 * @param {string} left
 * @param {string} right
 * @returns {number}
 */
export function compareCodePoints(left, right) {
  let i = 0;
  let j = 0;
  while (i < left.length && j < right.length) {
    const a = left.codePointAt(i);
    const b = right.codePointAt(j);
    if (a !== b) {
      return compareNumbers(a, b);
    }
    i += codeUnitWidth(a);
    j += codeUnitWidth(b);
  }
  return compareNumbers(left.length - i, right.length - j);
}

/**
 * Counts the code points of a string (not its UTF-16 code units).
 * @param {string} text
 * @returns {number}
 */
export function codePointLength(text) {
  let count = 0;
  for (let i = 0; i < text.length; i += codeUnitWidth(text.codePointAt(i))) {
    count += 1;
  }
  return count;
}

/**
 * Reverses a comparator (ascending becomes descending).
 * @template T
 * @param {(a: T, b: T) => number} comparator
 * @returns {(a: T, b: T) => number}
 */
export function descending(comparator) {
  return (a, b) => comparator(b, a);
}

/**
 * Builds a comparator that orders by a derived key.
 * @template T, K
 * @param {(item: T) => K} keyOf
 * @param {(a: K, b: K) => number} compareKeys
 * @returns {(a: T, b: T) => number}
 */
export function comparingBy(keyOf, compareKeys) {
  return (a, b) => compareKeys(keyOf(a), keyOf(b));
}

/**
 * Chains comparators: the first non-zero result wins (lexicographic order on keys).
 * @template T
 * @param {...((a: T, b: T) => number)} comparators
 * @returns {(a: T, b: T) => number}
 */
export function thenComparing(...comparators) {
  return (a, b) => {
    for (const comparator of comparators) {
      const result = comparator(a, b);
      if (result !== 0) {
        return result;
      }
    }
    return 0;
  };
}

/** Sorts a copy of a list of strings by code points and removes duplicates. */
export function sortedUniqueStrings(values) {
  return [...new Set(values)].sort(compareCodePoints);
}
