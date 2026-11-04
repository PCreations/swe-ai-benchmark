import { DepreciationMethod, InventoryLimits } from './vocabulary.mjs';

/**
 * Rules on the (method, useful life) pair (doc §3.1).
 */

/**
 * A declining-balance life must be a whole number of years, at least three.
 * Linear and none accept any life in 1..600.
 * @param {string} method
 * @param {number} usefulLifeMonths
 * @returns {boolean}
 */
export function isValidMethodLife(method, usefulLifeMonths) {
  if (method !== DepreciationMethod.DECLINING) {
    return true;
  }
  return usefulLifeMonths % 12 === 0 && usefulLifeMonths >= 36;
}

/**
 * The effective policy of a new item: values given on the item, else the
 * category's (doc §5.3, control 5).
 * @param {{ method?: string, useful_life_months?: number }} given
 * @param {{ method: string, useful_life_months: number }} category
 * @returns {{ method: string, usefulLifeMonths: number }}
 */
export function effectivePolicy(given, category) {
  return {
    method: given.method ?? category.method,
    usefulLifeMonths: given.useful_life_months ?? category.useful_life_months,
  };
}

/**
 * The policy of a new category with documented defaults applied.
 * @param {{ method?: string, useful_life_months?: number }} given
 * @returns {{ method: string, usefulLifeMonths: number }}
 */
export function categoryPolicyWithDefaults(given) {
  return {
    method: given.method ?? DepreciationMethod.LINEAR,
    usefulLifeMonths: given.useful_life_months ?? InventoryLimits.DEFAULT_USEFUL_LIFE,
  };
}
