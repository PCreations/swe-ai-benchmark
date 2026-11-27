import { nameKeyOf } from '../support/text-normalization.mjs';

/**
 * Category entity (doc §3.1). Categories are immutable once created.
 */

/**
 * @typedef {object} Category
 * @property {string} category_id
 * @property {string} name normalised text
 * @property {string | null} parent_id
 * @property {number} depth 1..3
 * @property {string} method default method of new items
 * @property {number} useful_life_months default life of new items
 */

/**
 * Builds a new category record.
 * @param {object} spec
 * @param {string} spec.categoryId
 * @param {string} spec.name
 * @param {Category | null} spec.parent
 * @param {{ method: string, usefulLifeMonths: number }} spec.policy
 * @returns {Category}
 */
export function newCategory({ categoryId, name, parent, policy }) {
  return {
    category_id: categoryId,
    name,
    parent_id: parent === null ? null : parent.category_id,
    depth: parent === null ? 1 : parent.depth + 1,
    method: policy.method,
    useful_life_months: policy.usefulLifeMonths,
  };
}

/**
 * Category view returned by the operations.
 * @param {Category} category
 * @param {number} itemCount items whose direct category it is
 * @returns {object}
 */
export function categoryView(category, itemCount) {
  return {
    category_id: category.category_id,
    name: category.name,
    parent_id: category.parent_id,
    depth: category.depth,
    method: category.method,
    useful_life_months: category.useful_life_months,
    item_count: itemCount,
  };
}

/**
 * True when two categories are siblings (same parent, or both roots).
 * @param {Category} category
 * @param {string | null} parentId
 * @returns {boolean}
 */
export function hasParent(category, parentId) {
  return category.parent_id === parentId;
}

/**
 * Name key of a category (for uniqueness and sibling ordering).
 * @param {Category} category
 * @returns {string}
 */
export function categoryNameKey(category) {
  return nameKeyOf(category.name);
}
