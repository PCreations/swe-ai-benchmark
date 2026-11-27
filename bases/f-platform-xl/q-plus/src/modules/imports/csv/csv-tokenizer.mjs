import { ParseErrorReason, QUOTE } from './csv-characters.mjs';
import { CsvCursor } from './csv-cursor.mjs';

/**
 * RFC 4180 (extended) record automaton (doc §5.2).
 *
 * The text is read character by character with no normalisation. Only `"`,
 * CR, LF and the separator are meaningful; every other character is copied
 * as is. Lines are counted from 1, including inside quoted fields.
 */

/**
 * Read error raised inside the automaton and caught by {@link tokenizeCsv}.
 */
export class CsvSyntaxError extends Error {
  /**
   * @param {string} reason a {@link ParseErrorReason}
   * @param {number} line physical line
   */
  constructor(reason, line) {
    super(reason);
    this.name = 'CsvSyntaxError';
    this.reason = reason;
    this.line = line;
  }
}

/**
 * Reads the content of a quoted field up to its closing quote; the cursor
 * is just after the opening quote. `""` gives a literal quote; line ends
 * and separators are kept.
 * @param {CsvCursor} cursor
 * @param {number} startLine line of the opening quote
 * @returns {string}
 */
function readQuotedContent(cursor, startLine) {
  let value = '';
  while (!cursor.atEnd()) {
    if (cursor.atEscapedQuote()) {
      value += QUOTE;
      cursor.advance();
      cursor.advance();
    } else if (cursor.current() === QUOTE) {
      cursor.advance();
      return value;
    } else if (cursor.atLineBreak()) {
      value += cursor.consumeLineBreak();
    } else {
      value += cursor.current();
      cursor.advance();
    }
  }
  throw new CsvSyntaxError(ParseErrorReason.UNTERMINATED_QUOTE, startLine);
}

/**
 * Reads a quoted field; after the closing quote only a separator, a line
 * end or the end of text may follow.
 * @param {CsvCursor} cursor on the opening quote
 * @returns {string}
 */
function readQuotedField(cursor) {
  const startLine = cursor.line;
  cursor.advance();
  const value = readQuotedContent(cursor, startLine);
  if (!cursor.atFieldBoundary()) {
    throw new CsvSyntaxError(ParseErrorReason.INVALID_QUOTE, cursor.line);
  }
  return value;
}

/**
 * Reads a simple field; a quote inside it is an error.
 * @param {CsvCursor} cursor
 * @returns {string}
 */
function readSimpleField(cursor) {
  const start = cursor.position;
  while (!cursor.atFieldBoundary()) {
    if (cursor.current() === QUOTE) {
      throw new CsvSyntaxError(ParseErrorReason.INVALID_QUOTE, cursor.line);
    }
    cursor.advance();
  }
  return cursor.sliceFrom(start);
}

/**
 * Reads one record whose first character is not a line end. A separator
 * opens the next field (so a trailing separator gives a last empty field);
 * a line end or the end of text closes the record.
 * @param {CsvCursor} cursor
 * @returns {{ line: number, fields: string[] }}
 */
function readRecord(cursor) {
  const record = { line: cursor.line, fields: [] };
  for (;;) {
    record.fields.push(cursor.current() === QUOTE ? readQuotedField(cursor) : readSimpleField(cursor));
    if (cursor.atEnd()) {
      return record;
    }
    if (!cursor.atSeparator()) {
      cursor.consumeLineBreak();
      return record;
    }
    cursor.advance();
  }
}

/**
 * Splits the text into records, skipping empty lines.
 * @param {string} text BOM already removed
 * @param {string} separator
 * @returns {{ records: Array<{ line: number, fields: string[] }>, error: { reason: string, line: number } | null }}
 */
export function tokenizeCsv(text, separator) {
  const cursor = new CsvCursor(text, separator);
  const records = [];
  try {
    while (!cursor.atEnd()) {
      if (cursor.atLineBreak()) {
        cursor.consumeLineBreak();
      } else {
        records.push(readRecord(cursor));
      }
    }
  } catch (error) {
    if (error instanceof CsvSyntaxError) {
      return { records: [], error: { reason: error.reason, line: error.line } };
    }
    throw error;
  }
  return { records, error: null };
}
