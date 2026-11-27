import { profileOf, NO_BREAK_SPACE } from './locale-profiles.mjs';
import { formatMagnitude } from './number-format.mjs';

/**
 * Euro amounts given in cents (§5.4). With `a = |value|`, units
 * `U = ⌊a / 100⌋` grouped like numbers and cents `C = a mod 100` on two
 * digits:
 *
 * - en: `-`? `€` U `.` C            → `€1,234.56`, `-€0.05`
 * - others: `-`? U `,` C U+00A0 `€`  → `1 234,56 €`, `-0,05 €`
 */

const EURO = '€';

/**
 * @param {string} locale
 * @param {number} cents integer
 * @returns {string}
 */
export function formatMoney(locale, cents) {
  const sign = cents < 0 ? '-' : '';
  const magnitude = Math.abs(cents);
  const units = formatMagnitude(locale, Math.floor(magnitude / 100));
  const fraction = String(magnitude % 100).padStart(2, '0');
  if (profileOf(locale).currencyPosition === 'prefix') {
    return `${sign}${EURO}${units}.${fraction}`;
  }
  return `${sign}${units},${fraction}${NO_BREAK_SPACE}${EURO}`;
}
