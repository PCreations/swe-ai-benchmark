import { compareCodePoints } from '../support/strings.mjs';

/**
 * Per-location quantities of an item (doc §3.2).
 *
 * The stock is stored as an array of `{ location, quantity }` with strictly
 * positive quantities, kept sorted by location (code points). It is never
 * mutated in place: every change returns a new array.
 */

/**
 * @typedef {{ location: string, quantity: number }} StockLine
 */

/**
 * Total quantity of a stock.
 * @param {StockLine[]} stock
 * @returns {number}
 */
export function stockTotal(stock) {
  return stock.reduce((sum, line) => sum + line.quantity, 0);
}

/**
 * Quantity at one (normalised) location, 0 when absent.
 * @param {StockLine[]} stock
 * @param {string} location
 * @returns {number}
 */
export function quantityAt(stock, location) {
  const line = stock.find((entry) => entry.location === location);
  return line === undefined ? 0 : line.quantity;
}

/**
 * Returns a new stock where `location` holds `quantity`; a location whose
 * quantity reaches 0 disappears.
 * @param {StockLine[]} stock
 * @param {string} location
 * @param {number} quantity non-negative
 * @returns {StockLine[]}
 */
export function withQuantityAt(stock, location, quantity) {
  const others = stock.filter((entry) => entry.location !== location);
  if (quantity > 0) {
    others.push({ location, quantity });
  }
  return others.sort((left, right) => compareCodePoints(left.location, right.location));
}

/**
 * Returns a new stock where `delta` is added at `location`.
 * @param {StockLine[]} stock
 * @param {string} location
 * @param {number} delta signed
 * @returns {StockLine[]}
 */
export function withDeltaAt(stock, location, delta) {
  return withQuantityAt(stock, location, quantityAt(stock, location) + delta);
}

/**
 * Copy of the stock for output (already sorted, positive only).
 * @param {StockLine[]} stock
 * @returns {StockLine[]}
 */
export function stockView(stock) {
  return stock.map((line) => ({ location: line.location, quantity: line.quantity }));
}
