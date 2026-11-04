/**
 * Text normalisation rules of §2.4: single-line texts, comment bodies and tag
 * lists. Each function returns the normalised value or raises
 * `INVALID_ARGUMENT`.
 */

import { rejectArgument } from '../shared/errors.mjs';
import { uniqueSortedTexts } from '../shared/ordering.mjs';
import { isTagText } from './json-shapes.mjs';

const LINE_BLANK_RUN = /[\t\n\r ]+/g;
const LINE_FORBIDDEN = /[\u0000-\u001F\u007F]/;
const BODY_EDGE_BLANKS = /^[\t\n ]+|[\t\n ]+$/g;
const BODY_FORBIDDEN = /[\u0000-\u0008\u000B-\u001F\u007F]/;

/** Maximum number of tags accepted before de-duplication. */
export const MAX_TAGS = 10;

/** Bounds of a comment body, in code points. */
export const BODY_LENGTH = Object.freeze({ min: 1, max: 5000 });

/**
 * Length in Unicode code points.
 * @param {string} text
 * @returns {number}
 */
export function codePointLength(text) {
  return Array.from(text).length;
}

/**
 * Raises unless the length of `text` lies within the bounds.
 * @param {string} text
 * @param {number} min
 * @param {number} max
 */
function assertCodePointLength(text, min, max) {
  const length = codePointLength(text);
  if (length < min || length > max) {
    rejectArgument('text length out of bounds');
  }
}

/**
 * Normalises a single-line text (title, holiday label, escalation reason).
 * @param {unknown} raw
 * @param {number} min minimal length in code points
 * @param {number} max maximal length in code points
 * @returns {string}
 */
export function normalizeLineText(raw, min, max) {
  if (typeof raw !== 'string') {
    rejectArgument('line must be a string');
  }
  const text = raw.normalize('NFC').replace(LINE_BLANK_RUN, ' ').replace(/^ | $/g, '');
  if (LINE_FORBIDDEN.test(text)) {
    rejectArgument('control character in line');
  }
  assertCodePointLength(text, min, max);
  return text;
}

/**
 * Normalises a comment body: NFC, line breaks unified to `\n`, edge blanks
 * trimmed, inner blanks kept.
 * @param {unknown} raw
 * @returns {string}
 */
export function normalizeCommentBody(raw) {
  if (typeof raw !== 'string') {
    rejectArgument('body must be a string');
  }
  const text = raw.normalize('NFC').replace(/\r\n/g, '\n').replace(/\r/g, '\n').replace(BODY_EDGE_BLANKS, '');
  if (BODY_FORBIDDEN.test(text)) {
    rejectArgument('control character in body');
  }
  assertCodePointLength(text, BODY_LENGTH.min, BODY_LENGTH.max);
  return text;
}

/**
 * Validates, de-duplicates and sorts a tag list.
 * @param {unknown} raw
 * @returns {string[]}
 */
export function normalizeTagList(raw) {
  if (!Array.isArray(raw) || raw.length > MAX_TAGS) {
    rejectArgument('tags must be an array of at most 10 items');
  }
  if (!raw.every(isTagText)) {
    rejectArgument('invalid tag');
  }
  return uniqueSortedTexts(raw);
}
