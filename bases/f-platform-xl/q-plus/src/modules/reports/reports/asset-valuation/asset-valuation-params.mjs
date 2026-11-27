import { failNotFound } from '../../shared/reports-error.mjs';
import { optionalField } from '../../validation/field-schema.mjs';
import { enumType, INVENTORY_ID_TYPE } from '../../validation/scalar-types.mjs';
import { DATE_TYPE } from '../../validation/temporal-types.mjs';

/** Parameters and business checks of `reports.asset_valuation` (doc §5.1). */

export const ASSET_GROUPINGS = Object.freeze(['category', 'root']);
export const ASSET_SORTS = Object.freeze(['category', 'book_value']);

export const ASSET_VALUATION_PARAM_SPECS = Object.freeze([
  optionalField('as_of', DATE_TYPE, '@today'),
  optionalField('category_id', INVENTORY_ID_TYPE),
  optionalField('group_by', enumType(ASSET_GROUPINGS), 'category'),
  optionalField('sort', enumType(ASSET_SORTS), 'category'),
]);

/**
 * Step 4: NOT_FOUND when `category_id` is given and unknown in the org.
 * @param {object} params resolved params
 * @param {{ org: string }} context
 */
export function checkAssetCategoryExists(params, sources, context) {
  if (params.category_id === null) return;
  const categories = sources.inventory.categories(context.org);
  if (!categories.some((category) => category.category_id === params.category_id)) failNotFound();
}
