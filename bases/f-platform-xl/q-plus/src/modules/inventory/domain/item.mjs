import { asciiUpperCase } from '../support/strings.mjs';
import { ItemStatus } from './vocabulary.mjs';

/**
 * Item entity (doc §3.2) and lifecycle predicates (doc §3.5).
 */

/**
 * @typedef {object} Item
 * @property {string} item_id
 * @property {string} name
 * @property {string} category_id
 * @property {string | null} serial
 * @property {string} status
 * @property {number} cost_cents
 * @property {number} salvage_cents
 * @property {string} in_service_date
 * @property {string} method
 * @property {number} useful_life_months
 * @property {import('./stock-ledger.mjs').StockLine[]} stock
 * @property {number} maintenance_cost_cents
 * @property {string} created_at
 * @property {{ plan_id: string | null, started_at: string } | null} session
 * @property {{ date: string, proceeds_cents: number, book_value_cents: number, gain_cents: number } | null} disposal
 */

/**
 * Builds a new active item. The stock is set by the caller.
 * @param {object} values validated `create_item` arguments
 * @param {{ method: string, usefulLifeMonths: number }} policy effective policy
 * @param {string} at request instant
 * @returns {Item}
 */
export function newItem(values, policy, at) {
  return {
    item_id: values.item_id,
    name: values.name,
    category_id: values.category_id,
    serial: values.serial ?? null,
    status: ItemStatus.ACTIVE,
    cost_cents: values.cost_cents,
    salvage_cents: values.salvage_cents ?? 0,
    in_service_date: values.in_service_date,
    method: policy.method,
    useful_life_months: policy.usefulLifeMonths,
    stock: [],
    maintenance_cost_cents: 0,
    created_at: at,
    session: null,
    disposal: null,
  };
}

/**
 * Uniqueness key of a serial number (ASCII upper case).
 * @param {string} serial
 * @returns {string}
 */
export function serialKey(serial) {
  return asciiUpperCase(serial);
}

/**
 * @param {Item} item
 * @returns {boolean}
 */
export function isRetired(item) {
  return item.status === ItemStatus.RETIRED;
}

/**
 * @param {Item} item
 * @returns {boolean}
 */
export function isInMaintenance(item) {
  return item.status === ItemStatus.IN_MAINTENANCE;
}

/**
 * @param {Item} item
 * @returns {boolean}
 */
export function isActive(item) {
  return item.status === ItemStatus.ACTIVE;
}
