import { profileOf } from './locale-profiles.mjs';

/**
 * Integer formatting (§5.3): decimal digits of `|value|`, grouped by three
 * from the right when the digit count reaches the language threshold,
 * prefixed by `-` when negative.
 */

/**
 * Inserts a separator every three digits from the right.
 * @param {string} digits
 * @param {string} separator
 * @returns {string}
 */
export function groupDigits(digits, separator) {
  const groups = [];
  for (let end = digits.length; end > 0; end -= 3) {
    groups.unshift(digits.slice(Math.max(0, end - 3), end));
  }
  return groups.join(separator);
}

/**
 * Formats a non-negative integer with the grouping rules of a language.
 * @param {string} locale
 * @param {number} magnitude non-negative integer
 * @returns {string}
 */
export function formatMagnitude(locale, magnitude) {
  const profile = profileOf(locale);
  const digits = String(magnitude);
  if (digits.length < profile.groupingThreshold) return digits;
  return groupDigits(digits, profile.groupSeparator);
}

/**
 * @param {string} locale
 * @param {number} value integer
 * @returns {string}
 */
export function formatInteger(locale, value) {
  const sign = value < 0 ? '-' : '';
  return sign + formatMagnitude(locale, Math.abs(value));
}
