import { addCounters, zeroCounters } from '../../shared/collections.mjs';
import { basisPointsOrNull } from '../../shared/rounding.mjs';

/** Aggregation of valued items (asset_valuation, dashboard). */

/** Summed quantities of a group of valued items. */
export const VALUATION_FIELDS = Object.freeze(['count', 'cost_cents', 'accumulated_cents', 'book_value_cents']);

/** An empty tally. */
export function emptyValuationTally() {
  return zeroCounters(VALUATION_FIELDS);
}

/**
 * Adds one valued item to a tally.
 * @param {{ cost_cents: number, accumulated_cents: number, book_value_cents: number }} item
 */
export function addItemToTally(tally, item) {
  return addCounters(tally, { count: 1, ...item }, VALUATION_FIELDS);
}

/** Tally of a list of valued items. */
export function tallyItems(items) {
  const tally = emptyValuationTally();
  for (const item of items) addItemToTally(tally, item);
  return tally;
}

/**
 * The tally completed with `depreciation_bp = arrondi(accumulated × 10000 / cost)`,
 * null when the cost is zero.
 */
export function withDepreciationRatio(tally) {
  return { ...tally, depreciation_bp: basisPointsOrNull(tally.accumulated_cents, tally.cost_cents) };
}
