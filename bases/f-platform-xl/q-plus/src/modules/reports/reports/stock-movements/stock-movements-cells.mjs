import { addCounters, zeroCounters } from '../../shared/collections.mjs';

/** Contribution of inventory movements to (location, month) cells (doc §5.2). */

/** The eight quantities of a cell, in output order. */
export const STOCK_QUANTITY_FIELDS = Object.freeze([
  'movements', 'in_qty', 'out_qty', 'transfer_in', 'transfer_out', 'adjustment', 'disposed', 'net',
]);

/** A fresh cell. */
export function emptyStockCell(location, month) {
  return { location, month, ...zeroCounters(STOCK_QUANTITY_FIELDS) };
}

/**
 * Contributions of a movement: a list of `[location, field, amount]`.
 * A transfer contributes to two cells.
 */
export function movementContributions(movement) {
  switch (movement.kind) {
    case 'initial':
    case 'receipt':
      return [[movement.location, 'in_qty', movement.quantity]];
    case 'issue':
      return [[movement.location, 'out_qty', movement.quantity]];
    case 'transfer':
      return [
        [movement.location, 'transfer_out', movement.quantity],
        [movement.to_location, 'transfer_in', movement.quantity],
      ];
    case 'adjustment':
      return [[movement.location, 'adjustment', movement.delta]];
    default:
      return [[movement.location, 'disposed', movement.quantity]];
  }
}

/** net = in + transfer_in + adjustment − out − transfer_out − disposed. */
export function stockNet(cell) {
  return cell.in_qty + cell.transfer_in + cell.adjustment - cell.out_qty - cell.transfer_out - cell.disposed;
}

/** Applies one contribution to its cell (one movement more in that cell). */
export function applyContribution(cell, field, amount) {
  cell.movements += 1;
  cell[field] += amount;
  cell.net = stockNet(cell);
}

/** Sums cells into a subtotal (or total) of the eight quantities. */
export function sumStockCells(cells) {
  const sums = zeroCounters(STOCK_QUANTITY_FIELDS);
  for (const cell of cells) addCounters(sums, cell, STOCK_QUANTITY_FIELDS);
  return sums;
}
