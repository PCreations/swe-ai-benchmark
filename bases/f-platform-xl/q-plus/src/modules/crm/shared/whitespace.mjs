/**
 * Character-level helpers used by the normalisation rules.
 *
 * The doc only ever treats four characters as "spaces": U+0020, tab, LF and CR. Every other
 * Unicode space is an ordinary character, so `String.prototype.trim` must not be used.
 */

/** One or more of the four space characters. */
const FORMAT_SPACE_RUN = /[ \t\n\r]+/g;

/** Leading or trailing runs of documented spaces. */
const FORMAT_SPACE_EDGES = /^[ \t\n\r]+|[ \t\n\r]+$/g;

/** Uppercase ASCII letters. */
const ASCII_UPPERCASE = /[A-Z]/g;

/** Removes leading and trailing documented spaces. */
export function trimFormatSpaces(text) {
  return text.replace(FORMAT_SPACE_EDGES, '');
}

/** Replaces every run of documented spaces with a single U+0020. */
export function collapseFormatSpaces(text) {
  return text.replace(FORMAT_SPACE_RUN, ' ');
}

/** Lowercases the ASCII letters A–Z only; every other character is kept as is. */
export function lowerAscii(text) {
  return text.replace(ASCII_UPPERCASE, (letter) => String.fromCharCode(letter.charCodeAt(0) + 32));
}

/** Tells whether a single character is an ASCII decimal digit. */
export function isAsciiDigit(character) {
  return /^[0-9]$/.test(character);
}

/** Keeps only the ASCII digits of a text, in order. */
export function asciiDigitsOf(text) {
  return text.replace(/[^0-9]/g, '');
}
