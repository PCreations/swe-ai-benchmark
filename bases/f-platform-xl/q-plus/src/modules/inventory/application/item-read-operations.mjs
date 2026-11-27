import { subtreeIds } from '../domain/category-tree.mjs';
import { disposalView, itemListRow, itemView, maintenanceSessionView } from '../domain/item-views.mjs';
import { quantityAt } from '../domain/stock-ledger.mjs';
import { valueItemAt } from '../domain/valuation-rules.mjs';
import { InventoryLimits } from '../domain/vocabulary.mjs';
import { successResponse } from '../errors/error-codes.mjs';
import { dateOfInstant } from '../support/date-arithmetic.mjs';
import { compareCodePoints } from '../support/strings.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { getItemSchema, listItemsSchema } from '../validation/catalog-schemas.mjs';
import { requireItem, requireOptionalCategory } from './entity-lookups.mjs';
import { paginateAfterCursor } from './pagination.mjs';

/**
 * `inventory.get_item` and `inventory.list_items` (doc §5.4, §5.6).
 */

/**
 * Reads one item with its valuation, session and disposal.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function getItemOperation(store, args, at) {
  const values = validateArguments(args, getItemSchema);
  const item = requireItem(store.read(values.org), values.item_id);
  return successResponse({
    item: itemView(item),
    valuation: valueItemAt(item, values.as_of ?? dateOfInstant(at)),
    maintenance: maintenanceSessionView(item),
    disposal: disposalView(item),
  });
}

/**
 * Builds the filter predicate of `list_items`.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {{ category_id?: string, status?: string, location?: string }} filters
 * @returns {(item: import('../domain/item.mjs').Item) => boolean}
 */
function itemListFilter(book, filters) {
  const categoryIds = filters.category_id === undefined ? null : subtreeIds(book.categories.values(), filters.category_id);
  return (item) =>
    (categoryIds === null || categoryIds.has(item.category_id)) &&
    (filters.status === undefined || item.status === filters.status) &&
    (filters.location === undefined || quantityAt(item.stock, filters.location) > 0);
}

/**
 * Lists items with filters and cursor pagination.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function listItemsOperation(store, args) {
  const values = validateArguments(args, listItemsSchema);
  const book = store.read(values.org);
  requireOptionalCategory(book, values.category_id);
  const filtered = book.itemsInIdOrder().filter(itemListFilter(book, values));
  const { page, nextCursor } = paginateAfterCursor(filtered, {
    cursor: values.cursor,
    limit: values.limit ?? InventoryLimits.DEFAULT_ITEM_PAGE,
    keyOf: (item) => item.item_id,
    isAfter: (key, cursor) => compareCodePoints(key, cursor) > 0,
  });
  return successResponse({ items: page.map(itemListRow), next_cursor: nextCursor });
}
