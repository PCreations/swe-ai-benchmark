import { failNotFound } from '../../shared/reports-error.mjs';
import { dateOfInstant } from '../../time/instant.mjs';
import { optionalField } from '../../validation/field-schema.mjs';
import { INVENTORY_ID_TYPE, LOCATION_TYPE } from '../../validation/scalar-types.mjs';
import { MONTH_INTERVAL_SPECS } from '../common/period-params.mjs';
import { requireMonthInterval } from '../common/range-checks.mjs';

/** Parameters and checks of `reports.stock_movements` (doc §5.2). */

/** Longest accepted interval, in months. */
export const STOCK_MOVEMENTS_MAX_MONTHS = 24;

export const STOCK_MOVEMENTS_PARAM_SPECS = Object.freeze([
  ...MONTH_INTERVAL_SPECS,
  optionalField('location', LOCATION_TYPE),
  optionalField('item_id', INVENTORY_ID_TYPE),
]);

/** Step 3: inverted bounds or more than 24 months. */
export function checkStockMovementsRange(params) {
  requireMonthInterval(params.from_month, params.to_month, STOCK_MOVEMENTS_MAX_MONTHS);
}

/**
 * Step 4: NOT_FOUND when `item_id` is given and designates no item of the
 * org (whatever its status, retired included).
 * @param {{ org: string, at: string }} context
 */
export function checkStockItemExists(params, sources, context) {
  if (params.item_id === null) return;
  if (!sources.inventory.itemExists(context.org, params.item_id, dateOfInstant(context.at))) failNotFound();
}
