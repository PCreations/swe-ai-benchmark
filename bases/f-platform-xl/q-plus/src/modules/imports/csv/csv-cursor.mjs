import { CARRIAGE_RETURN, LINE_FEED, QUOTE, isLineBreak } from './csv-characters.mjs';

/**
 * Reading position over the CSV text, with the physical line counter
 * (doc §5.2: a line end is CRLF counted once, CR alone or LF alone).
 */
export class CsvCursor {
  /**
   * @param {string} text BOM already removed
   * @param {string} separator
   */
  constructor(text, separator) {
    this.text = text;
    this.separator = separator;
    this.position = 0;
    this.line = 1;
  }

  /** @returns {boolean} */
  atEnd() {
    return this.position >= this.text.length;
  }

  /** @returns {string | undefined} the current character */
  current() {
    return this.text[this.position];
  }

  /** @returns {string | undefined} the character after the current one */
  next() {
    return this.text[this.position + 1];
  }

  /** Moves past the current character. */
  advance() {
    this.position += 1;
  }

  /** @returns {boolean} true on a doubled quote `""` */
  atEscapedQuote() {
    return this.current() === QUOTE && this.next() === QUOTE;
  }

  /** @returns {boolean} true on a CR or LF */
  atLineBreak() {
    return isLineBreak(this.current());
  }

  /** @returns {boolean} true on the separator */
  atSeparator() {
    return this.current() === this.separator;
  }

  /**
   * Consumes one line end (CRLF counts once), increments the line counter
   * and returns the consumed characters.
   * @returns {string}
   */
  consumeLineBreak() {
    const length = this.current() === CARRIAGE_RETURN && this.next() === LINE_FEED ? 2 : 1;
    const consumed = this.text.slice(this.position, this.position + length);
    this.position += length;
    this.line += 1;
    return consumed;
  }

  /** @returns {boolean} true when the current character ends a field */
  atFieldBoundary() {
    return this.atEnd() || this.atSeparator() || this.atLineBreak();
  }

  /**
   * Text between `start` and the current position.
   * @param {number} start
   * @returns {string}
   */
  sliceFrom(start) {
    return this.text.slice(start, this.position);
  }
}
