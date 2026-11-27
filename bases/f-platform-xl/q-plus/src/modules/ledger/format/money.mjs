/**
 * Amount rendering for text exports: cents to units with two decimals, `.` as separator, no
 * thousands separator and no sign (§4.15 csv).
 */

/** Cents in one unit. */
export const CENTS_PER_UNIT = 100;

/**
 * Renders a non-negative amount of cents as units (`120050` → `1200.50`, `5` → `0.05`).
 * @param {number} cents non-negative integer
 * @returns {string}
 */
export function formatCentsAsUnits(cents) {
  const units = Math.floor(cents / CENTS_PER_UNIT);
  const remainder = cents % CENTS_PER_UNIT;
  return `${units}.${String(remainder).padStart(2, '0')}`;
}
