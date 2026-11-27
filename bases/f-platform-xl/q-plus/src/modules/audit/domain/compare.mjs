/**
 * Locale independent comparisons: strings by Unicode code points (§2.2).
 */

/**
 * Compares two strings code point by code point.
 * @param {string} left
 * @param {string} right
 * @returns {number}
 */
export function compareByCodePoints(left, right) {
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
 * Sorted copy of strings, code point order.
 * @param {Iterable<string>} values
 * @returns {string[]}
 */
export function sortedByCodePoints(values) {
  return [...values].sort(compareByCodePoints);
}
