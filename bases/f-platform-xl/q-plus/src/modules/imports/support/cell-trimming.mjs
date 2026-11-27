import { lowerAsciiLetters } from './code-point-strings.mjs';

/**
 * "Rogner" and header keys (doc §2).
 */

/**
 * True for the two characters removed by trimming: U+0020 and U+0009.
 * @param {string} char
 * @returns {boolean}
 */
function isTrimmable(char) {
  return char === ' ' || char === '\t';
}

/**
 * Removes leading and trailing spaces (U+0020) and tabs (U+0009) only; a
 * no-break space is kept.
 * @param {string} value
 * @returns {string}
 */
export function trimSpacesAndTabs(value) {
  let start = 0;
  let end = value.length;
  while (start < end && isTrimmable(value[start])) {
    start += 1;
  }
  while (end > start && isTrimmable(value[end - 1])) {
    end -= 1;
  }
  return value.slice(start, end);
}

/**
 * A column name as stored: trimmed, then NFC.
 * @param {string} rawName
 * @returns {string}
 */
export function normalizeColumnName(rawName) {
  return trimSpacesAndTabs(rawName).normalize('NFC');
}

/**
 * Header key: trimmed, NFC, ASCII `A-Z` lower-cased (`"  Libellé "` and
 * `"libellé"` share a key; `"LIBELLÉ"` does not).
 * @param {string} rawName
 * @returns {string}
 */
export function headerKeyOf(rawName) {
  return lowerAsciiLetters(normalizeColumnName(rawName));
}
