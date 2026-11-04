import { DepreciationMethod } from '../vocabulary.mjs';
import { decliningAccumulatedWithinLife, decliningRateBasisPoints } from './declining-depreciation.mjs';
import { linearAccumulatedWithinLife } from './linear-depreciation.mjs';

/**
 * Accumulated depreciation `A(m)` for any method (doc §4).
 */

/**
 * @typedef {object} DepreciationTerms
 * @property {string} method
 * @property {number} useful_life_months
 * @property {number} cost_cents
 * @property {number} salvage_cents
 */

/**
 * Depreciable base `B = cost − salvage`.
 * @param {DepreciationTerms} terms
 * @returns {number}
 */
export function depreciableBase(terms) {
  return terms.cost_cents - terms.salvage_cents;
}

/**
 * `A(m)`: 0 for `none`, for `m <= 0` and for a zero base; the whole base
 * once the life is over; otherwise the method's within-life formula.
 * @param {DepreciationTerms} terms
 * @param {number} months whole months elapsed since the in-service date
 * @returns {number}
 */
export function accumulatedDepreciation(terms, months) {
  const base = depreciableBase(terms);
  if (terms.method === DepreciationMethod.NONE || months <= 0 || base === 0) {
    return 0;
  }
  if (months >= terms.useful_life_months) {
    return base;
  }
  if (terms.method === DepreciationMethod.DECLINING) {
    return decliningAccumulatedWithinLife(base, terms.useful_life_months, months);
  }
  return linearAccumulatedWithinLife(base, terms.useful_life_months, months);
}

/**
 * The `rate_bp` of a depreciation schedule: the declining rate, or `null`
 * for the other methods.
 * @param {DepreciationTerms} terms
 * @returns {number | null}
 */
export function scheduleRateBasisPoints(terms) {
  if (terms.method !== DepreciationMethod.DECLINING) {
    return null;
  }
  return decliningRateBasisPoints(terms.useful_life_months);
}
