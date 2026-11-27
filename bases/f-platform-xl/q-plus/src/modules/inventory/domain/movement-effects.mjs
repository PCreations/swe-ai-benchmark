import { quantityAt, stockTotal, withDeltaAt, withQuantityAt } from './stock-ledger.mjs';
import { InventoryLimits, MovementKind } from './vocabulary.mjs';

/**
 * Effect of a recorded movement on an item's stock (doc §5.7).
 *
 * Each function returns `{ stock, delta }` on success, or `null` when the
 * movement would leave the documented range (OUT_OF_RANGE).
 */

/**
 * @typedef {{ stock: import('./stock-ledger.mjs').StockLine[], delta: number }} MovementEffect
 */

/**
 * Receipt: adds `quantity` at `location`, total capped at 1 000 000.
 * @param {import('./stock-ledger.mjs').StockLine[]} stock
 * @param {{ location: string, quantity: number }} movement
 * @returns {MovementEffect | null}
 */
function receiptEffect(stock, movement) {
  if (stockTotal(stock) + movement.quantity > InventoryLimits.MAX_QUANTITY) {
    return null;
  }
  return { stock: withDeltaAt(stock, movement.location, movement.quantity), delta: movement.quantity };
}

/**
 * Issue: removes `quantity` from `location`, never below zero.
 * @param {import('./stock-ledger.mjs').StockLine[]} stock
 * @param {{ location: string, quantity: number }} movement
 * @returns {MovementEffect | null}
 */
function issueEffect(stock, movement) {
  if (movement.quantity > quantityAt(stock, movement.location)) {
    return null;
  }
  return { stock: withDeltaAt(stock, movement.location, -movement.quantity), delta: -movement.quantity };
}

/**
 * Transfer: moves `quantity` from `location` to `to_location`; total unchanged.
 * @param {import('./stock-ledger.mjs').StockLine[]} stock
 * @param {{ location: string, to_location: string, quantity: number }} movement
 * @returns {MovementEffect | null}
 */
function transferEffect(stock, movement) {
  if (movement.quantity > quantityAt(stock, movement.location)) {
    return null;
  }
  const drained = withDeltaAt(stock, movement.location, -movement.quantity);
  return { stock: withDeltaAt(drained, movement.to_location, movement.quantity), delta: 0 };
}

/**
 * Adjustment: sets the counted quantity at `location`.
 * @param {import('./stock-ledger.mjs').StockLine[]} stock
 * @param {{ location: string, quantity: number }} movement
 * @returns {MovementEffect | null}
 */
function adjustmentEffect(stock, movement) {
  const before = quantityAt(stock, movement.location);
  if (stockTotal(stock) - before + movement.quantity > InventoryLimits.MAX_QUANTITY) {
    return null;
  }
  return { stock: withQuantityAt(stock, movement.location, movement.quantity), delta: movement.quantity - before };
}

const EFFECT_BY_KIND = Object.freeze({
  [MovementKind.RECEIPT]: receiptEffect,
  [MovementKind.ISSUE]: issueEffect,
  [MovementKind.TRANSFER]: transferEffect,
  [MovementKind.ADJUSTMENT]: adjustmentEffect,
});

/**
 * Computes the effect of a recordable movement.
 * @param {import('./stock-ledger.mjs').StockLine[]} stock current stock
 * @param {{ kind: string, location: string, to_location?: string, quantity: number }} movement
 * @returns {MovementEffect | null}
 */
export function computeMovementEffect(stock, movement) {
  return EFFECT_BY_KIND[movement.kind](stock, movement);
}

/**
 * True for the kinds refused while the item is in maintenance.
 * @param {string} kind
 * @returns {boolean}
 */
export function isOutboundKind(kind) {
  return kind === MovementKind.ISSUE || kind === MovementKind.TRANSFER;
}
