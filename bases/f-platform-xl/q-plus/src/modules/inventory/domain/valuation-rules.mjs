import { monthsElapsed } from '../support/date-arithmetic.mjs';
import { accumulatedDepreciation } from './depreciation/accumulated-depreciation.mjs';
import { ItemStatus } from './vocabulary.mjs';

/**
 * Value of an item at a date (doc §4.4) and inclusion in a fleet
 * valuation (doc §4.5).
 */

/**
 * @typedef {object} Valuation
 * @property {string} as_of
 * @property {number} months_elapsed
 * @property {number} accumulated_cents
 * @property {number} book_value_cents
 */

/**
 * True when the item is retired and the disposal date is on or before `asOf`.
 * @param {object} item stored item
 * @param {string} asOf
 * @returns {boolean}
 */
export function isDisposedBy(item, asOf) {
  return item.status === ItemStatus.RETIRED && item.disposal !== null && asOf >= item.disposal.date;
}

/**
 * The computation date: the disposal date once disposed, else `asOf`.
 * @param {object} item
 * @param {string} asOf
 * @returns {string}
 */
export function valuationComputationDate(item, asOf) {
  return isDisposedBy(item, asOf) ? item.disposal.date : asOf;
}

/**
 * Valuation object of §4.4.
 * @param {object} item stored item
 * @param {string} asOf
 * @returns {Valuation}
 */
export function valueItemAt(item, asOf) {
  const months = monthsElapsed(item.in_service_date, valuationComputationDate(item, asOf));
  const accumulated = accumulatedDepreciation(item, months);
  return {
    as_of: asOf,
    months_elapsed: months,
    accumulated_cents: accumulated,
    book_value_cents: isDisposedBy(item, asOf) ? 0 : item.cost_cents - accumulated,
  };
}

/**
 * Book value as if the item were still active (used when disposing).
 * @param {object} item
 * @param {string} date
 * @returns {number}
 */
export function bookValueWhileActive(item, date) {
  return item.cost_cents - accumulatedDepreciation(item, monthsElapsed(item.in_service_date, date));
}

/**
 * Inclusion rule: in service on `asOf` and not disposed by `asOf`.
 * @param {object} item
 * @param {string} asOf
 * @returns {boolean}
 */
export function isCountedAt(item, asOf) {
  return item.in_service_date <= asOf && !isDisposedBy(item, asOf);
}
