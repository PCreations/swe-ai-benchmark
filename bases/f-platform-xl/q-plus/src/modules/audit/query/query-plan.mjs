/**
 * Plans of `query` and `count`: the normalised arguments regrouped into what the evaluation needs.
 */
import { pickFilters } from '../validation/filter-fields.mjs';

/**
 * @typedef {object} QueryPlan
 * @property {string} org
 * @property {EventFilters} filters
 * @property {'asc'|'desc'} order
 * @property {number} limit
 * @property {{order: string, seq: number}|undefined} cursor
 */

/**
 * @typedef {object} CountPlan
 * @property {string} org
 * @property {EventFilters} filters
 * @property {string} groupBy
 * @property {number} top
 */

/**
 * @param {Record<string, any>} parsed arguments of `query`
 * @returns {QueryPlan}
 */
export function buildQueryPlan(parsed) {
  return {
    org: parsed.org,
    filters: pickFilters(parsed),
    order: parsed.order,
    limit: parsed.limit,
    cursor: parsed.cursor,
  };
}

/**
 * @param {Record<string, any>} parsed arguments of `count`
 * @returns {CountPlan}
 */
export function buildCountPlan(parsed) {
  return { org: parsed.org, filters: pickFilters(parsed), groupBy: parsed.group_by, top: parsed.top };
}
