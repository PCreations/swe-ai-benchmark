import { compareByKeys } from '../support/strings.mjs';
import { categoryNameKey, hasParent } from './category.mjs';

/**
 * Tree queries over the categories of one organisation.
 */

const compareSiblings = compareByKeys([categoryNameKey, (category) => category.category_id]);

/**
 * Children of `parentId` (or the roots when `null`), sorted by name key then
 * identifier.
 * @param {Iterable<import('./category.mjs').Category>} categories
 * @param {string | null} parentId
 * @returns {import('./category.mjs').Category[]}
 */
export function sortedChildren(categories, parentId) {
  return Array.from(categories)
    .filter((category) => hasParent(category, parentId))
    .sort(compareSiblings);
}

/**
 * Pre-order traversal: each category is followed by its whole subtree
 * before its next sibling.
 * @param {Iterable<import('./category.mjs').Category>} categories
 * @returns {import('./category.mjs').Category[]}
 */
export function preorderCategories(categories) {
  const all = Array.from(categories);
  const ordered = [];
  const visit = (parentId) => {
    for (const child of sortedChildren(all, parentId)) {
      ordered.push(child);
      visit(child.category_id);
    }
  };
  visit(null);
  return ordered;
}

/**
 * Identifiers of a category and all its descendants.
 * @param {Iterable<import('./category.mjs').Category>} categories
 * @param {string} rootId
 * @returns {Set<string>}
 */
export function subtreeIds(categories, rootId) {
  const all = Array.from(categories);
  const ids = new Set([rootId]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const category of all) {
      if (category.parent_id !== null && ids.has(category.parent_id) && !ids.has(category.category_id)) {
        ids.add(category.category_id);
        grew = true;
      }
    }
  }
  return ids;
}

/**
 * True when a sibling of the future category already uses the name key.
 * @param {Iterable<import('./category.mjs').Category>} categories
 * @param {string | null} parentId
 * @param {string} nameKey
 * @returns {boolean}
 */
export function siblingNameTaken(categories, parentId, nameKey) {
  for (const category of categories) {
    if (hasParent(category, parentId) && categoryNameKey(category) === nameKey) {
      return true;
    }
  }
  return false;
}
