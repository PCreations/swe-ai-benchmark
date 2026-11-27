import { isRetired } from '../domain/item.mjs';
import { itemView } from '../domain/item-views.mjs';
import { InventoryErrorCode, successResponse } from '../errors/error-codes.mjs';
import { rejectWhen } from '../errors/operation-error.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { updateItemSchema } from '../validation/catalog-schemas.mjs';
import { requireItem, requireOptionalCategory } from './entity-lookups.mjs';

/**
 * `inventory.update_item` (doc §5.5).
 */

/**
 * True when a new non-null serial is held by another item.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string} itemId
 * @param {string | null | undefined} serial
 * @returns {boolean}
 */
function serialTakenByAnother(book, itemId, serial) {
  if (serial === undefined || serial === null) {
    return false;
  }
  const holder = book.serialHolder(serial);
  return holder !== null && holder !== itemId;
}

/**
 * The item with the provided fields replaced; method and life never change.
 * @param {import('../domain/item.mjs').Item} item
 * @param {{ name?: string, category_id?: string, serial?: string | null }} values
 * @returns {import('../domain/item.mjs').Item}
 */
function itemWithChanges(item, values) {
  return {
    ...item,
    name: values.name ?? item.name,
    category_id: values.category_id ?? item.category_id,
    serial: values.serial === undefined ? item.serial : values.serial,
  };
}

/**
 * Updates name, category and/or serial of an item.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function updateItemOperation(store, args) {
  const values = validateArguments(args, updateItemSchema);
  const book = store.read(values.org);
  const item = requireItem(book, values.item_id);
  requireOptionalCategory(book, values.category_id);
  rejectWhen(isRetired(item), InventoryErrorCode.FAILED_PRECONDITION);
  rejectWhen(serialTakenByAnother(book, item.item_id, values.serial), InventoryErrorCode.CONFLICT);
  const updated = itemWithChanges(item, values);
  store.write(values.org).putItem(updated);
  store.committed();
  return successResponse({ item: itemView(updated) });
}
