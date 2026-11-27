import { asciiLowerCase, codePointLength } from './strings.mjs';

/**
 * Free-text normalisation (doc §2.4).
 */

const LINE_BREAKING_CHARACTERS = /[\t\n\r]/g;
const CONTROL_CHARACTERS = /[\u0000-\u001F\u007F]/;
const SPACE_RUNS = / {2,}/g;

/**
 * Normalises a received text: NFC, tab/LF/CR to space, rejection of the
 * remaining control characters, collapse of space runs, trimming of U+0020
 * only, then a length check in code points.
 * @param {string} raw text as received
 * @param {number} maxLength inclusive upper bound in code points
 * @returns {string | undefined} the normalised text, or `undefined` when invalid
 */
export function normalizeFreeText(raw, maxLength) {
  const spaced = raw.normalize('NFC').replace(LINE_BREAKING_CHARACTERS, ' ');
  if (CONTROL_CHARACTERS.test(spaced)) {
    return undefined;
  }
  const collapsed = trimAsciiSpaces(spaced.replace(SPACE_RUNS, ' '));
  const length = codePointLength(collapsed);
  if (length < 1 || length > maxLength) {
    return undefined;
  }
  return collapsed;
}

/**
 * Removes leading and trailing U+0020 characters only (a no-break space is
 * not a space for this purpose).
 * @param {string} value
 * @returns {string}
 */
export function trimAsciiSpaces(value) {
  let start = 0;
  let end = value.length;
  while (start < end && value[start] === ' ') {
    start += 1;
  }
  while (end > start && value[end - 1] === ' ') {
    end -= 1;
  }
  return value.slice(start, end);
}

/**
 * The name key of a normalised text: only ASCII `A-Z` are lower-cased
 * (`"ÉTÉ"` gives `"Été"`). Used for name uniqueness and category ordering.
 * @param {string} normalizedText
 * @returns {string}
 */
export function nameKeyOf(normalizedText) {
  return asciiLowerCase(normalizedText);
}
