import { categoryView, newCategory } from '../domain/category.mjs';
import { preorderCategories, siblingNameTaken } from '../domain/category-tree.mjs';
import { categoryPolicyWithDefaults } from '../domain/depreciation-policy.mjs';
import { InventoryLimits } from '../domain/vocabulary.mjs';
import { InventoryErrorCode, successResponse } from '../errors/error-codes.mjs';
import { rejectWhen } from '../errors/operation-error.mjs';
import { nameKeyOf } from '../support/text-normalization.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { createCategorySchema, listCategoriesSchema } from '../validation/catalog-schemas.mjs';
import { requireCategory } from './entity-lookups.mjs';

/**
 * `inventory.create_category` and `inventory.list_categories` (doc §5.1, §5.2).
 */

/**
 * Resolves the parent of a new category: none for a root, else an existing
 * category that is not already at the maximum depth.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string | undefined} parentId
 * @returns {import('../domain/category.mjs').Category | null}
 */
function resolveParentCategory(book, parentId) {
  if (parentId === undefined) {
    return null;
  }
  const parent = requireCategory(book, parentId);
  rejectWhen(parent.depth >= InventoryLimits.MAX_CATEGORY_DEPTH, InventoryErrorCode.FAILED_PRECONDITION);
  return parent;
}

/**
 * Creates a category.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function createCategoryOperation(store, args) {
  const values = validateArguments(args, createCategorySchema);
  const book = store.read(values.org);
  rejectWhen(book.findCategory(values.category_id) !== undefined, InventoryErrorCode.ALREADY_EXISTS);
  const parent = resolveParentCategory(book, values.parent_id);
  const parentId = parent === null ? null : parent.category_id;
  rejectWhen(siblingNameTaken(book.categories.values(), parentId, nameKeyOf(values.name)), InventoryErrorCode.CONFLICT);
  const category = newCategory({
    categoryId: values.category_id,
    name: values.name,
    parent,
    policy: categoryPolicyWithDefaults(values),
  });
  store.write(values.org).categories.set(category.category_id, category);
  store.committed();
  return successResponse({ category: categoryView(category, 0) });
}

/**
 * Category views of an organisation in tree pre-order.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @returns {object[]}
 */
export function categoryViewsInTreeOrder(book) {
  const counts = book.itemCountsByCategory();
  return preorderCategories(book.categories.values()).map((category) =>
    categoryView(category, counts.get(category.category_id) ?? 0),
  );
}

/**
 * Lists the categories of an organisation.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function listCategoriesOperation(store, args) {
  const values = validateArguments(args, listCategoriesSchema);
  return successResponse({ categories: categoryViewsInTreeOrder(store.read(values.org)) });
}
