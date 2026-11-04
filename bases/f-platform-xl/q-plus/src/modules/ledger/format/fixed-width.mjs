/**
 * Fixed-width field helpers (§4.15 `fixed`). Widths are counted in code points.
 */

/**
 * Decimal digits left-padded with zeros to the width.
 * @param {number} value non-negative integer
 * @param {number} width
 * @returns {string}
 */
export function zeroPadded(value, width) {
  return String(value).padStart(width, '0');
}

/**
 * Text truncated to the first `width` code points, then right-padded with spaces.
 * @param {string} text
 * @param {number} width
 * @returns {string}
 */
export function spacePadded(text, width) {
  const codePoints = Array.from(text).slice(0, width);
  return codePoints.join('') + ' '.repeat(width - codePoints.length);
}

/**
 * A run of spaces.
 * @param {number} width
 * @returns {string}
 */
export function blankField(width) {
  return ' '.repeat(width);
}

/**
 * Calendar date `AAAA-MM-JJ` rendered as `AAAAMMJJ`.
 * @param {string} date
 * @returns {string}
 */
export function compactDate(date) {
  return date.replaceAll('-', '');
}
