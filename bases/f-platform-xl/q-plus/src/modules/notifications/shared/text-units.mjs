/**
 * Text helpers. Lengths are counted in Unicode code points and strings are
 * compared code point by code point (§2.2).
 */

/** Ellipsis appended by {@link truncateText} (U+2026). */
export const ELLIPSIS = '…';

/**
 * @param {string} text
 * @returns {string}
 */
export function nfc(text) {
  return text.normalize('NFC');
}

/**
 * @param {string} text
 * @returns {number}
 */
export function codePointLength(text) {
  let length = 0;
  for (const _codePoint of text) length += 1;
  return length;
}

/**
 * `tronquer(s, N)` (§5.6): unchanged when at most N code points, otherwise
 * the first N − 1 code points followed by `…`.
 * @param {string} text
 * @param {number} limit
 * @returns {string}
 */
export function truncateText(text, limit) {
  const codePoints = Array.from(text);
  if (codePoints.length <= limit) return text;
  return codePoints.slice(0, limit - 1).join('') + ELLIPSIS;
}

/**
 * Code point order of two strings.
 * @param {string} left
 * @param {string} right
 * @returns {number}
 */
export function compareByCodePoint(left, right) {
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
 * Text before the first `\n` (the whole text when there is none).
 * @param {string} text
 * @returns {string}
 */
export function firstLineOf(text) {
  const newline = text.indexOf('\n');
  return newline < 0 ? text : text.slice(0, newline);
}

/**
 * Removes leading and trailing U+0020 spaces only (§4.1).
 * @param {string} text
 * @returns {string}
 */
export function trimAsciiSpaces(text) {
  let start = 0;
  let end = text.length;
  while (start < end && text[start] === ' ') start += 1;
  while (end > start && text[end - 1] === ' ') end -= 1;
  return text.slice(start, end);
}
