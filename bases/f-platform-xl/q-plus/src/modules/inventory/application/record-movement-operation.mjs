import { isInMaintenance, isRetired } from '../domain/item.mjs';
import { computeMovementEffect, isOutboundKind } from '../domain/movement-effects.mjs';
import { movementView } from '../domain/movement.mjs';
import { stockTotal, stockView } from '../domain/stock-ledger.mjs';
import { InventoryErrorCode, successResponse } from '../errors/error-codes.mjs';
import { rejectWhen } from '../errors/operation-error.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { recordMovementSchema } from '../validation/stock-schemas.mjs';
import { requireItem } from './entity-lookups.mjs';

/**
 * `inventory.record_movement` (doc §5.7).
 */

/**
 * Lifecycle controls 3 and 4: no movement on a retired item; no issue or
 * transfer while in maintenance.
 * @param {import('../domain/item.mjs').Item} item
 * @param {string} kind
 */
function checkItemAcceptsMovement(item, kind) {
  rejectWhen(isRetired(item), InventoryErrorCode.FAILED_PRECONDITION);
  rejectWhen(isInMaintenance(item) && isOutboundKind(kind), InventoryErrorCode.FAILED_PRECONDITION);
}

/**
 * Records a receipt, issue, transfer or adjustment.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function recordMovementOperation(store, args, at) {
  const values = validateArguments(args, recordMovementSchema);
  const item = requireItem(store.read(values.org), values.item_id);
  checkItemAcceptsMovement(item, values.kind);
  const effect = computeMovementEffect(item.stock, values);
  rejectWhen(effect === null, InventoryErrorCode.OUT_OF_RANGE);
  const book = store.write(values.org);
  item.stock = effect.stock;
  const movement = book.appendMovement({
    itemId: item.item_id,
    kind: values.kind,
    location: values.location,
    toLocation: values.to_location,
    quantity: values.quantity,
    delta: effect.delta,
    at,
    note: values.note,
  });
  store.committed();
  return successResponse({
    movement: movementView(movement),
    quantity: stockTotal(item.stock),
    stock: stockView(item.stock),
  });
}
