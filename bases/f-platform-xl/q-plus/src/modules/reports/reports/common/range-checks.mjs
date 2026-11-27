import { failOutOfRange } from '../../shared/reports-error.mjs';
import { weekSpanLength } from '../../time/iso-week.mjs';
import { monthSpanLength } from '../../time/month-arithmetic.mjs';

/** Interval checks of step 3 of §2.9, applied to resolved values. */

/**
 * OUT_OF_RANGE when the bounds are inverted or the month interval is too long.
 * @param {string} first 'AAAA-MM'
 * @param {string} last 'AAAA-MM'
 */
export function requireMonthInterval(first, last, maxMonths) {
  if (first > last || monthSpanLength(first, last) > maxMonths) failOutOfRange();
}

/**
 * OUT_OF_RANGE when the bounds are inverted or the week interval is too long.
 * @param {string} first 'AAAA-Www'
 * @param {string} last 'AAAA-Www'
 */
export function requireWeekInterval(first, last, maxWeeks) {
  if (first > last || weekSpanLength(first, last) > maxWeeks) failOutOfRange();
}

/** OUT_OF_RANGE when both optional bounds are given and inverted. */
export function requireOptionalBoundsOrder(first, last) {
  if (first !== null && last !== null && first > last) failOutOfRange();
}

/** A step of §2.9 that does not exist for a report. */
export function noCheck() {}
