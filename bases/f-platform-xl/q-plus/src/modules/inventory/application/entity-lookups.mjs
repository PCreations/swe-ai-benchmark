import { InventoryErrorCode } from '../errors/error-codes.mjs';
import { raiseInventoryError } from '../errors/operation-error.mjs';

/**
 * Lookups that raise NOT_FOUND, shared by the services.
 */

/**
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string} itemId
 * @returns {import('../domain/item.mjs').Item}
 */
export function requireItem(book, itemId) {
  const item = book.findItem(itemId);
  if (item === undefined) {
    raiseInventoryError(InventoryErrorCode.NOT_FOUND);
  }
  return item;
}

/**
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string} categoryId
 * @returns {import('../domain/category.mjs').Category}
 */
export function requireCategory(book, categoryId) {
  const category = book.findCategory(categoryId);
  if (category === undefined) {
    raiseInventoryError(InventoryErrorCode.NOT_FOUND);
  }
  return category;
}

/**
 * Checks an optional category filter: NOT_FOUND when given and unknown.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string | undefined} categoryId
 */
export function requireOptionalCategory(book, categoryId) {
  if (categoryId !== undefined) {
    requireCategory(book, categoryId);
  }
}

/**
 * Checks an optional item filter: NOT_FOUND when given and unknown.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string | undefined} itemId
 */
export function requireOptionalItem(book, itemId) {
  if (itemId !== undefined) {
    requireItem(book, itemId);
  }
}

/**
 * Plan of the given item: NOT_FOUND when unknown or attached to another item.
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string} planId
 * @param {string} itemId
 * @returns {import('../domain/maintenance-plan.mjs').MaintenancePlan}
 */
export function requirePlanOfItem(book, planId, itemId) {
  const plan = book.findPlan(planId);
  if (plan === undefined || plan.item_id !== itemId) {
    raiseInventoryError(InventoryErrorCode.NOT_FOUND);
  }
  return plan;
}
