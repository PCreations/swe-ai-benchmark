/**
 * Free-text normalisation (doc §2.4) and name folding (doc §2.5).
 */
import { collapseFormatSpaces, lowerAscii, trimFormatSpaces } from './whitespace.mjs';

/** Combining diacritical marks removed by the fold (U+0300 to U+036F). */
const COMBINING_MARKS = /[\u0300-\u036f]/g;

/** Runs of characters outside `[a-z0-9]`, turned into one separator by the fold. */
const NON_FOLD_RUN = /[^a-z0-9]+/g;

/** Leading or trailing U+0020 left by the fold. */
const EDGE_SPACES = /^ +| +$/g;

/**
 * Normalised text `normText(s)`: NFC, every run of documented spaces collapsed into one space,
 * then the leading and trailing space removed. Case and accents are kept.
 * @param {string} raw
 * @returns {string}
 */
export function normText(raw) {
  return trimFormatSpaces(collapseFormatSpaces(raw.normalize('NFC')));
}

/**
 * The comparison fold `fold(s)`: NFD, combining marks U+0300–U+036F dropped, ASCII lowercased,
 * every run outside `[a-z0-9]` replaced by one space, edges trimmed. The result only contains
 * `[a-z0-9 ]`.
 * @param {string} raw
 * @returns {string}
 */
export function fold(raw) {
  const withoutMarks = raw.normalize('NFD').replace(COMBINING_MARKS, '');
  return lowerAscii(withoutMarks).replace(NON_FOLD_RUN, ' ').replace(EDGE_SPACES, '');
}

/**
 * The tokens of a text: the space-separated pieces of its fold (none for an empty fold).
 * @param {string} raw
 * @returns {string[]}
 */
export function foldTokens(raw) {
  const folded = fold(raw);
  return folded === '' ? [] : folded.split(' ');
}
