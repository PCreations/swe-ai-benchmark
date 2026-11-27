import { compareCodePoints } from '../support/strings.mjs';

/**
 * Aggregations of a fleet valuation (doc §5.14).
 */

/**
 * @typedef {object} ValueTotals
 * @property {number} count
 * @property {number} cost_cents
 * @property {number} accumulated_cents
 * @property {number} book_value_cents
 */

/**
 * @returns {ValueTotals}
 */
function emptyTotals() {
  return { count: 0, cost_cents: 0, accumulated_cents: 0, book_value_cents: 0 };
}

/**
 * Adds one value line to running totals (in place).
 * @param {ValueTotals} totals
 * @param {{ cost_cents: number, accumulated_cents: number, book_value_cents: number }} line
 */
function accumulateLine(totals, line) {
  totals.count += 1;
  totals.cost_cents += line.cost_cents;
  totals.accumulated_cents += line.accumulated_cents;
  totals.book_value_cents += line.book_value_cents;
}

/**
 * Totals over every line (zeros when empty).
 * @param {object[]} lines
 * @returns {ValueTotals}
 */
export function summarizeTotals(lines) {
  const totals = emptyTotals();
  for (const line of lines) {
    accumulateLine(totals, line);
  }
  return totals;
}

/**
 * One entry per direct category with at least one line, sorted by
 * `category_id` (no roll-up to the parents).
 * @param {Array<{ category_id: string }>} lines
 * @returns {Array<ValueTotals & { category_id: string }>}
 */
export function summarizeByCategory(lines) {
  const groups = new Map();
  for (const line of lines) {
    if (!groups.has(line.category_id)) {
      groups.set(line.category_id, { category_id: line.category_id, ...emptyTotals() });
    }
    accumulateLine(groups.get(line.category_id), line);
  }
  return Array.from(groups.values()).sort((a, b) => compareCodePoints(a.category_id, b.category_id));
}
