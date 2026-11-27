import { effectivePolicy, isValidMethodLife } from '../domain/depreciation-policy.mjs';
import { newItem } from '../domain/item.mjs';
import { itemView } from '../domain/item-views.mjs';
import { withQuantityAt } from '../domain/stock-ledger.mjs';
import { MovementKind } from '../domain/vocabulary.mjs';
import { InventoryErrorCode, successResponse } from '../errors/error-codes.mjs';
import { rejectWhen } from '../errors/operation-error.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { createItemSchema } from '../validation/catalog-schemas.mjs';
import { requireCategory } from './entity-lookups.mjs';

/**
 * `inventory.create_item` (doc §5.3).
 */

/**
 * Runs the business controls 2 to 5 and returns the effective policy.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {object} values validated arguments
 * @returns {{ method: string, usefulLifeMonths: number }}
 */
function checkNewItem(book, values) {
  rejectWhen(book.findItem(values.item_id) !== undefined, InventoryErrorCode.ALREADY_EXISTS);
  const category = requireCategory(book, values.category_id);
  rejectWhen(values.serial !== undefined && book.serialHolder(values.serial) !== null, InventoryErrorCode.CONFLICT);
  const policy = effectivePolicy(values, category);
  rejectWhen(!isValidMethodLife(policy.method, policy.usefulLifeMonths), InventoryErrorCode.FAILED_PRECONDITION);
  return policy;
}

/**
 * Stores the item and, for a positive quantity, its `initial` movement.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {import('../domain/item.mjs').Item} item
 * @param {string} location
 * @param {number} quantity
 * @param {string} at
 */
function commitNewItem(book, item, location, quantity, at) {
  book.putItem(item);
  if (quantity === 0) {
    return;
  }
  item.stock = withQuantityAt(item.stock, location, quantity);
  book.appendMovement({
    itemId: item.item_id,
    kind: MovementKind.INITIAL,
    location,
    quantity,
    delta: quantity,
    at,
  });
}

/**
 * Creates an item.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @param {string} at request instant
 * @returns {object}
 */
export function createItemOperation(store, args, at) {
  const values = validateArguments(args, createItemSchema);
  const policy = checkNewItem(store.read(values.org), values);
  const item = newItem(values, policy, at);
  commitNewItem(store.write(values.org), item, values.location, values.quantity ?? 1, at);
  store.committed();
  return successResponse({ item: itemView(item) });
}
