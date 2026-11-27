/**
 * Dates, periods and month arithmetic (§2.2, §3.4-4, §4.12, §4.13). Every value has a fixed
 * format, so dates and periods compare as strings.
 */

/**
 * Period (`AAAA-MM`) of a date (`AAAA-MM-JJ`): its first seven characters.
 * @param {string} date
 * @returns {string}
 */
export function periodOfDate(date) {
  return date.slice(0, 7);
}

/**
 * Calendar date of an instant `AAAA-MM-JJTHH:MM:SSZ`: its first ten characters.
 * @param {string} instant
 * @returns {string}
 */
export function dateOfInstant(instant) {
  return instant.slice(0, 10);
}

/**
 * Period of an instant: its first seven characters.
 * @param {string} instant
 * @returns {string}
 */
export function periodOfInstant(instant) {
  return instant.slice(0, 7);
}

/**
 * Month ordinal `year × 12 + month` of a period, used for spans.
 * @param {string} period
 * @returns {number}
 */
export function monthOrdinal(period) {
  return Number(period.slice(0, 4)) * 12 + Number(period.slice(5, 7));
}

/**
 * Number of months from `from` to `to` (0 when equal).
 * @param {string} from
 * @param {string} to
 * @returns {number}
 */
export function monthDistance(from, to) {
  return monthOrdinal(to) - monthOrdinal(from);
}

/**
 * The month before a period (`2026-01` → `2025-12`, `2000-01` → `1999-12`).
 * @param {string} period
 * @returns {string}
 */
export function previousPeriod(period) {
  const zeroBased = monthOrdinal(period) - 1 - 1;
  const year = Math.floor(zeroBased / 12);
  const month = (zeroBased % 12) + 1;
  return `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}`;
}

/**
 * Whether a period is closed given the organisation lock (§3.4-4).
 * @param {string|null} closedThrough
 * @param {string} period
 * @returns {boolean}
 */
export function isPeriodClosed(closedThrough, period) {
  return closedThrough !== null && period <= closedThrough;
}

/**
 * Whether the period of a date is closed.
 * @param {string|null} closedThrough
 * @param {string} date
 * @returns {boolean}
 */
export function isDateInClosedPeriod(closedThrough, date) {
  return isPeriodClosed(closedThrough, periodOfDate(date));
}

/**
 * Inclusive range test on fixed-format strings (dates or periods).
 * @param {string} value
 * @param {string} from
 * @param {string} to
 * @returns {boolean}
 */
export function isWithin(value, from, to) {
  return value >= from && value <= to;
}
