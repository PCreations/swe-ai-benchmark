/**
 * Locale independent comparators. Strings are compared by Unicode code points (§2.2), never by
 * UTF-16 code units nor by locale collation.
 */

/**
 * Compares two strings code point by code point.
 * @param {string} left
 * @param {string} right
 * @returns {number} negative, zero or positive
 */
export function compareCodePoints(left, right) {
  let leftIndex = 0;
  let rightIndex = 0;
  while (leftIndex < left.length && rightIndex < right.length) {
    const leftPoint = left.codePointAt(leftIndex);
    const rightPoint = right.codePointAt(rightIndex);
    if (leftPoint !== rightPoint) {
      return leftPoint - rightPoint;
    }
    leftIndex += leftPoint > 0xffff ? 2 : 1;
    rightIndex += rightPoint > 0xffff ? 2 : 1;
  }
  return (left.length - leftIndex) - (right.length - rightIndex);
}

/**
 * Numeric comparator.
 * @param {number} left
 * @param {number} right
 * @returns {number}
 */
export function compareIntegers(left, right) {
  return left - right;
}

/**
 * Chains comparators: the first non-zero result wins.
 * @template T
 * @param {...((a: T, b: T) => number)} comparators
 * @returns {(a: T, b: T) => number}
 */
export function chainComparators(...comparators) {
  return (left, right) => {
    for (const comparator of comparators) {
      const result = comparator(left, right);
      if (result !== 0) {
        return result;
      }
    }
    return 0;
  };
}

/**
 * Sorts a copy of a list of records by one string field, in code point order.
 * @template T
 * @param {T[]} items
 * @param {(item: T) => string} keyOf
 * @returns {T[]}
 */
export function sortByTextKey(items, keyOf) {
  return [...items].sort((left, right) => compareCodePoints(keyOf(left), keyOf(right)));
}
