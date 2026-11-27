/**
 * Normalisation of free texts (`name`, `memo`, `label`), §2.3:
 * well-formed string, trim of SP/HT/LF/CR only, NFC, no control character, length in code points.
 */
import { invalidArgument } from '../errors/ledger-error.mjs';
import { countCodePoints } from './value-guards.mjs';

/** Leading or trailing run of the four trimmed characters (and no others). */
const EDGE_BLANKS = /^[ \u0009\u000A\u000D]+|[ \u0009\u000A\u000D]+$/g;

/** Characters refused after normalisation. */
const CONTROL_CHARACTER = /[\u0000-\u001F\u007F]/;

/**
 * Removes leading and trailing spaces, tabs, line feeds and carriage returns.
 * @param {string} text
 * @returns {string}
 */
export function trimTextEdges(text) {
  return text.replace(EDGE_BLANKS, '');
}

/**
 * @param {string} text
 * @returns {boolean}
 */
export function containsControlCharacter(text) {
  return CONTROL_CHARACTER.test(text);
}

/**
 * Normalises a free text and checks its length, or throws `INVALID_ARGUMENT`.
 * @param {unknown} value raw argument
 * @param {number} minLength minimum length in code points
 * @param {number} maxLength maximum length in code points
 * @returns {string} the normalised text, as stored and rendered
 */
export function normalizeFreeText(value, minLength, maxLength) {
  if (typeof value !== 'string' || !value.isWellFormed()) {
    throw invalidArgument('text must be a well-formed string');
  }
  const normalized = trimTextEdges(value).normalize('NFC');
  if (containsControlCharacter(normalized)) {
    throw invalidArgument('text contains a control character');
  }
  const length = countCodePoints(normalized);
  if (length < minLength || length > maxLength) {
    throw invalidArgument(`text length must be within ${minLength}..${maxLength}`);
  }
  return normalized;
}
