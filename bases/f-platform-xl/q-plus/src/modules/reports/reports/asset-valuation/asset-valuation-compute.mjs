import { groupFor } from '../../shared/collections.mjs';
import { byNumberDescending, byTextAscending, sortedCopy, thenBy } from '../../shared/ordering.mjs';
import { indexCategories, rootCategoryOf } from '../../sources/inventory-reader.mjs';
import { addItemToTally, emptyValuationTally, tallyItems, withDepreciationRatio } from '../common/valuation-tally.mjs';

/** Rows, subtotals and totals of `reports.asset_valuation` (doc §5.1). */

/** Order of the `by_method` subtotals. */
export const DEPRECIATION_METHODS = Object.freeze(['linear', 'declining', 'none']);

/** The grouping category of an item: its own category or its root. */
export function groupingCategory(index, categoryId, groupBy) {
  return groupBy === 'root' ? rootCategoryOf(index, categoryId) : index.get(categoryId);
}

/** One row per grouping category having at least one item, unsorted. */
export function buildAssetRows(items, categories, groupBy) {
  const index = indexCategories(categories);
  const groups = new Map();
  for (const item of items) {
    const category = groupingCategory(index, item.category_id, groupBy);
    const group = groupFor(groups, category.category_id, () => ({ category, tally: emptyValuationTally() }));
    addItemToTally(group.tally, item);
  }
  return [...groups.values()].map(assetRowOf);
}

/** @param {{ category: object, tally: Record<string, number> }} group */
export function assetRowOf(group) {
  const { category } = group;
  return { category_id: category.category_id, name: category.name, depth: category.depth, ...withDepreciationRatio(group.tally) };
}

/** Sorts rows by category id, or by book value descending then category id. */
export function sortAssetRows(rows, sort) {
  const byCategory = byTextAscending('category_id');
  if (sort === 'book_value') return sortedCopy(rows, thenBy(byNumberDescending('book_value_cents'), byCategory));
  return sortedCopy(rows, byCategory);
}

/** The three `by_method` subtotals, in the fixed order. */
export function buildMethodSubtotals(items) {
  return DEPRECIATION_METHODS.map((method) => ({
    method,
    ...withDepreciationRatio(tallyItems(items.filter((item) => item.method === method))),
  }));
}

/**
 * @param {object} params resolved params
 * @param {{ org: string }} context
 */
export function computeAssetValuation(params, sources, context) {
  const items = sources.inventory.valuedItems(context.org, params.as_of, params.category_id);
  const categories = sources.inventory.categories(context.org);
  const rows = sortAssetRows(buildAssetRows(items, categories, params.group_by), params.sort);
  return {
    rows,
    sections: { by_method: buildMethodSubtotals(items) },
    totals: withDepreciationRatio(tallyItems(items)),
  };
}
