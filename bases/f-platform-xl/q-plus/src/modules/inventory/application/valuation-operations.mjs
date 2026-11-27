import { subtreeIds } from '../domain/category-tree.mjs';
import { buildScheduleHeader, buildScheduleRows } from '../domain/depreciation/depreciation-schedule.mjs';
import { itemValueLine } from '../domain/item-views.mjs';
import { isCountedAt, valueItemAt } from '../domain/valuation-rules.mjs';
import { successResponse } from '../errors/error-codes.mjs';
import { dateOfInstant } from '../support/date-arithmetic.mjs';
import { validateArguments } from '../validation/argument-schema.mjs';
import { depreciationScheduleSchema, valuationSchema } from '../validation/stock-schemas.mjs';
import { requireItem, requireOptionalCategory } from './entity-lookups.mjs';
import { summarizeByCategory, summarizeTotals } from './valuation-summary.mjs';

/**
 * `inventory.depreciation_schedule` and `inventory.valuation`
 * (doc §5.13, §5.14), plus the `itemValues` read access (doc §9.2).
 */

/**
 * Theoretical depreciation table of one item.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function depreciationScheduleOperation(store, args) {
  const values = validateArguments(args, depreciationScheduleSchema);
  const item = requireItem(store.read(values.org), values.item_id);
  return successResponse({ ...buildScheduleHeader(item), rows: buildScheduleRows(item) });
}

/**
 * Value lines of the items counted at `asOf`, sorted by `item_id`,
 * optionally restricted to a category subtree (assumed to exist).
 * @param {import('../state/organization-book.mjs').OrganizationBook} book
 * @param {string} asOf
 * @param {string | undefined} categoryId
 * @returns {object[]}
 */
export function countedItemValues(book, asOf, categoryId) {
  const scope = categoryId === undefined ? null : subtreeIds(book.categories.values(), categoryId);
  return book
    .itemsInIdOrder()
    .filter((item) => (scope === null || scope.has(item.category_id)) && isCountedAt(item, asOf))
    .map((item) => itemValueLine(item, valueItemAt(item, asOf)));
}

/**
 * Valuation of the fleet (optionally of a category subtree) at a date.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function valuationOperation(store, args, at) {
  const values = validateArguments(args, valuationSchema);
  const book = store.read(values.org);
  requireOptionalCategory(book, values.category_id);
  const asOf = values.as_of ?? dateOfInstant(at);
  const lines = countedItemValues(book, asOf, values.category_id);
  return successResponse({
    as_of: asOf,
    items: lines.map(({ item_id, category_id, cost_cents, accumulated_cents, book_value_cents }) => ({
      item_id,
      category_id,
      cost_cents,
      accumulated_cents,
      book_value_cents,
    })),
    by_category: summarizeByCategory(lines),
    totals: summarizeTotals(lines),
  });
}
