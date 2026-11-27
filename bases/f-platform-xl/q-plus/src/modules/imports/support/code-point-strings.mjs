/**
 * Locale-independent string helpers for the imports module.
 */

/**
 * Orders two strings by Unicode code points (binary order).
 * @param {string} left
 * @param {string} right
 * @returns {number}
 */
export function orderByCodePoints(left, right) {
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
 * Number of code points of a string.
 * @param {string} value
 * @returns {number}
 */
export function countCodePoints(value) {
  let count = 0;
  for (const _char of value) {
    count += 1;
  }
  return count;
}

/**
 * True when the string has more than `limit` code points; stops counting
 * as soon as the limit is passed.
 * @param {string} value
 * @param {number} limit
 * @returns {boolean}
 */
export function exceedsCodePoints(value, limit) {
  if (value.length <= limit) {
    return false;
  }
  let count = 0;
  for (const _char of value) {
    count += 1;
    if (count > limit) {
      return true;
    }
  }
  return false;
}

/**
 * Lower-cases ASCII `A-Z` only.
 * @param {string} value
 * @returns {string}
 */
export function lowerAsciiLetters(value) {
  return value.replace(/[A-Z]/g, (letter) => String.fromCharCode(letter.charCodeAt(0) + 32));
}
