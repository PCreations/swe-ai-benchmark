import { groupFor } from '../../shared/collections.mjs';
import { byTextAscending, sortedCopy, thenBy } from '../../shared/ordering.mjs';
import { monthStartInstant, shiftMonth } from '../../time/month-arithmetic.mjs';
import { applyContribution, emptyStockCell, movementContributions, sumStockCells } from './stock-movements-cells.mjs';

/** Rows, subtotals and totals of `reports.stock_movements` (doc §5.2). */

/**
 * The instant window `[from_month-01, next(to_month)-01)`.
 * @returns {{ from: string, to: string, itemId: string | null }}
 */
export function stockWindow(params) {
  return {
    from: monthStartInstant(params.from_month),
    to: monthStartInstant(shiftMonth(params.to_month, 1)),
    itemId: params.item_id,
  };
}

/**
 * Builds the cells of a list of movements, keeping only `location` if given.
 * @param {string | null} location normalized
 */
export function buildStockCells(movements, location) {
  const cells = new Map();
  for (const movement of movements) {
    const month = movement.at.slice(0, 7);
    for (const [cellLocation, field, amount] of movementContributions(movement)) {
      if (location !== null && cellLocation !== location) continue;
      const cell = groupFor(cells, `${cellLocation}\u0000${month}`, () => emptyStockCell(cellLocation, month));
      applyContribution(cell, field, amount);
    }
  }
  return sortedCopy([...cells.values()], thenBy(byTextAscending('location'), byTextAscending('month')));
}

/**
 * One subtotal per location present, by location ascending.
 * @param {object[]} rows sorted rows
 */
export function buildLocationSubtotals(rows) {
  const byLocation = new Map();
  for (const row of rows) groupFor(byLocation, row.location, () => []).push(row);
  return [...byLocation.entries()].map(([location, cells]) => ({ location, ...sumStockCells(cells) }));
}

/** @param {{ org: string }} context */
export function computeStockMovements(params, sources, context) {
  const movements = sources.inventory.movementsBetween(context.org, stockWindow(params));
  const rows = buildStockCells(movements, params.location);
  return {
    rows,
    sections: { by_location: buildLocationSubtotals(rows) },
    totals: sumStockCells(rows),
  };
}
