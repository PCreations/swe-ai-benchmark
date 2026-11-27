import { addMonths } from '../../support/date-arithmetic.mjs';
import { DepreciationMethod } from '../vocabulary.mjs';
import { accumulatedDepreciation, depreciableBase, scheduleRateBasisPoints } from './accumulated-depreciation.mjs';

/**
 * Theoretical depreciation table of an item (doc §5.13). It ignores any
 * disposal: only the acquisition terms matter.
 */

/**
 * @typedef {object} ScheduleRow
 * @property {number} year
 * @property {string} start_date
 * @property {number} months
 * @property {number} opening_cents
 * @property {number} allowance_cents
 * @property {number} closing_cents
 */

/**
 * One row per year of service `k = 1 … ceil(L / 12)`; none for `none`.
 * @param {import('./accumulated-depreciation.mjs').DepreciationTerms & { in_service_date: string }} item
 * @returns {ScheduleRow[]}
 */
export function buildScheduleRows(item) {
  if (item.method === DepreciationMethod.NONE) {
    return [];
  }
  const years = Math.ceil(item.useful_life_months / 12);
  const rows = [];
  for (let year = 1; year <= years; year += 1) {
    rows.push(buildScheduleRow(item, year));
  }
  return rows;
}

/**
 * @param {import('./accumulated-depreciation.mjs').DepreciationTerms & { in_service_date: string }} item
 * @param {number} year 1-based year of service
 * @returns {ScheduleRow}
 */
function buildScheduleRow(item, year) {
  const startMonth = 12 * (year - 1);
  const endMonth = Math.min(12 * year, item.useful_life_months);
  const openingAccumulated = accumulatedDepreciation(item, startMonth);
  const closingAccumulated = accumulatedDepreciation(item, endMonth);
  return {
    year,
    start_date: addMonths(item.in_service_date, startMonth),
    months: endMonth - startMonth,
    opening_cents: item.cost_cents - openingAccumulated,
    allowance_cents: closingAccumulated - openingAccumulated,
    closing_cents: item.cost_cents - closingAccumulated,
  };
}

/**
 * Header of the schedule response: everything but `rows`.
 * @param {import('./accumulated-depreciation.mjs').DepreciationTerms & { item_id: string, in_service_date: string }} item
 * @returns {object}
 */
export function buildScheduleHeader(item) {
  return {
    item_id: item.item_id,
    method: item.method,
    useful_life_months: item.useful_life_months,
    rate_bp: scheduleRateBasisPoints(item),
    base_cents: depreciableBase(item),
    end_date: addMonths(item.in_service_date, item.useful_life_months),
  };
}
