/**
 * Locale-independent string helpers (doc §2.5).
 *
 * All comparisons are made by Unicode code point, never with the
 * host's locale-aware collation.
 */

/**
 * Compares two strings by code points (binary order).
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
    if (delta !== 0) {
      return delta;
    }
  }
  return a.length - b.length;
}

/**
 * Number of Unicode code points of a string (surrogate pairs count once).
 * @param {string} value
 * @returns {number}
 */
export function codePointLength(value) {
  let count = 0;
  for (const _char of value) {
    count += 1;
  }
  return count;
}

/**
 * Upper-cases ASCII letters `a-z` only; every other character is kept.
 * @param {string} value
 * @returns {string}
 */
export function asciiUpperCase(value) {
  return value.replace(/[a-z]/g, (letter) => String.fromCharCode(letter.charCodeAt(0) - 32));
}

/**
 * Lower-cases ASCII letters `A-Z` only; every other character is kept.
 * @param {string} value
 * @returns {string}
 */
export function asciiLowerCase(value) {
  return value.replace(/[A-Z]/g, (letter) => String.fromCharCode(letter.charCodeAt(0) + 32));
}

/**
 * Builds a comparator from a list of key extractors; ties on one key fall
 * through to the next. Keys are compared by code points when strings and
 * numerically otherwise.
 * @param {Array<(entry: any) => string | number>} extractors
 * @returns {(left: any, right: any) => number}
 */
export function compareByKeys(extractors) {
  return (left, right) => {
    for (const extract of extractors) {
      const order = compareScalars(extract(left), extract(right));
      if (order !== 0) {
        return order;
      }
    }
    return 0;
  };
}

/**
 * Compares two scalars of the same kind.
 * @param {string | number} left
 * @param {string | number} right
 * @returns {number}
 */
function compareScalars(left, right) {
  if (typeof left === 'number' && typeof right === 'number') {
    return left - right;
  }
  return compareCodePoints(String(left), String(right));
}
