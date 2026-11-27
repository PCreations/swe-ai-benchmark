import { categoryViewsInTreeOrder } from '../application/category-operations.mjs';
import { filterMovements } from '../application/movement-queries.mjs';
import { countedItemValues } from '../application/valuation-operations.mjs';
import { itemView } from '../domain/item-views.mjs';
import { movementView } from '../domain/movement.mjs';
import { valueItemAt } from '../domain/valuation-rules.mjs';

/**
 * Read accesses used by dependent modules (doc §9.2).
 *
 * They have no effect and do not validate their arguments: the caller has
 * already done so. An unknown organisation gives empty lists.
 */

/**
 * Keeps only the documented filter keys that are present (not undefined).
 * @param {object | undefined} filter
 * @returns {import('../application/movement-queries.mjs').MovementFilter}
 */
function pickMovementFilter(filter) {
  const picked = {};
  for (const key of ['item_id', 'kind', 'location', 'from', 'to']) {
    if (filter !== undefined && filter !== null && filter[key] !== undefined) {
      picked[key] = filter[key];
    }
  }
  return picked;
}

/**
 * The item view augmented with its valuation, or `null` when unknown.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {string} org
 * @param {string} itemId
 * @param {string} asOf
 * @returns {object | null}
 */
function readItemWithValuation(store, org, itemId, asOf) {
  const item = store.read(org).findItem(itemId);
  if (item === undefined) {
    return null;
  }
  return { ...itemView(item), valuation: valueItemAt(item, asOf) };
}

/**
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @returns {{
 *   listCategories: (org: string) => object[],
 *   itemValues: (org: string, asOf: string, categoryId?: string) => object[],
 *   listMovements: (org: string, filter?: object) => object[],
 *   getItem: (org: string, itemId: string, asOf: string) => object | null,
 * }}
 */
export function buildReadAccess(store) {
  return {
    listCategories: (org) => categoryViewsInTreeOrder(store.read(org)),
    itemValues: (org, asOf, categoryId) => countedItemValues(store.read(org), asOf, categoryId ?? undefined),
    listMovements: (org, filter) => filterMovements(store.read(org), pickMovementFilter(filter)).map(movementView),
    getItem: (org, itemId, asOf) => readItemWithValuation(store, org, itemId, asOf),
  };
}
