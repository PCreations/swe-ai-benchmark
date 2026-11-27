/**
 * Reads of `inventory` used by the reports (doc §3.1), through the `api`
 * documented in inventory §9.2. Nothing here writes to inventory.
 *
 * @typedef {object} CategoryView
 * @property {string} category_id
 * @property {string} name
 * @property {string | null} parent_id
 * @property {number} depth
 *
 * @typedef {object} ValuedItem
 * @property {string} item_id
 * @property {string} category_id
 * @property {string} method
 * @property {number} cost_cents
 * @property {number} accumulated_cents
 * @property {number} book_value_cents
 */

/**
 * @param {object} api inventory api
 * @returns {object} the inventory reader
 */
export function createInventoryReader(api) {
  return Object.freeze({
    /** @returns {CategoryView[]} */
    categories: (org) => api.listCategories(org),
    /** @returns {ValuedItem[]} */
    valuedItems: (org, asOf, categoryId) => readValuedItems(api, org, asOf, categoryId),
    movementsBetween: (org, window) => api.listMovements(org, movementFilter(window)),
    itemExists: (org, itemId, asOf) => api.getItem(org, itemId, asOf) !== null,
  });
}

/** Items counted at a date, optionally restricted to a category subtree. */
export function readValuedItems(api, org, asOf, categoryId) {
  if (categoryId === null) return api.itemValues(org, asOf);
  return api.itemValues(org, asOf, categoryId);
}

/**
 * Translates a movement window into the documented filter object.
 * @param {{ from: string, to: string, itemId?: string | null }} window
 *   instants, `from <= at < to`
 */
export function movementFilter(window) {
  const filter = { from: window.from, to: window.to };
  if (window.itemId !== undefined && window.itemId !== null) filter.item_id = window.itemId;
  return filter;
}

/** Index of categories by identifier. */
export function indexCategories(categories) {
  return new Map(categories.map((category) => [category.category_id, category]));
}

/** Root category of a category: follow parent_id up to a null parent. */
export function rootCategoryOf(index, categoryId) {
  let category = index.get(categoryId);
  while (category.parent_id !== null) category = index.get(category.parent_id);
  return category;
}
