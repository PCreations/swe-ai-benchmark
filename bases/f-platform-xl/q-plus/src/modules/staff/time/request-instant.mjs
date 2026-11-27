/**
 * Validation of the request clock `at` (`'AAAA-MM-JJTHH:MM:SSZ'`, UTC). The
 * staff module only stores it as text (`hired_at`, `deactivated_at`).
 */

import { monthLength } from './gregorian.mjs';

const UTC_INSTANT_PATTERN = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/;

/**
 * True when the text is a valid UTC instant.
 * @param {unknown} text
 * @returns {boolean}
 */
export function isUtcInstant(text) {
  const match = typeof text === 'string' ? UTC_INSTANT_PATTERN.exec(text) : null;
  if (match === null) {
    return false;
  }
  const [year, month, day, hour, minute, second] = match.slice(1).map(Number);
  const dateIsReal = year >= 1 && month >= 1 && month <= 12 && day >= 1 && day <= monthLength(year, month);
  return dateIsReal && hour <= 23 && minute <= 59 && second <= 59;
}
