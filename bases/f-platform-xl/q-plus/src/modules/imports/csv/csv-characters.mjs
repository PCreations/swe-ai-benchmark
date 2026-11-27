/**
 * Characters meaningful to the CSV reader (doc §5).
 */

export const BYTE_ORDER_MARK = '﻿';
export const QUOTE = '"';
export const CARRIAGE_RETURN = '\r';
export const LINE_FEED = '\n';

/** Separators accepted by `upload`, in detection tie-break order. */
export const CSV_SEPARATORS = Object.freeze([',', ';', '\t']);

/** The `delimiter` argument value requesting detection. */
export const AUTO_DELIMITER = 'auto';

/** Read errors (doc §5.3), stored as `parse_error.reason`. */
export const ParseErrorReason = Object.freeze({
  UNTERMINATED_QUOTE: 'unterminated_quote',
  INVALID_QUOTE: 'invalid_quote',
  EMPTY_FILE: 'empty_file',
  EMPTY_HEADER: 'empty_header',
  DUPLICATE_HEADER: 'duplicate_header',
});

/**
 * True for CR or LF.
 * @param {string | undefined} char
 * @returns {boolean}
 */
export function isLineBreak(char) {
  return char === CARRIAGE_RETURN || char === LINE_FEED;
}

/**
 * Removes one leading byte-order mark, if any.
 * @param {string} content
 * @returns {string}
 */
export function stripByteOrderMark(content) {
  return content.startsWith(BYTE_ORDER_MARK) ? content.slice(BYTE_ORDER_MARK.length) : content;
}
