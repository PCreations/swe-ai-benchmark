import { stockTotal, stockView } from './stock-ledger.mjs';

/**
 * Output shapes derived from an item (doc §3.2, §5.4, §5.6, §5.14).
 */

/**
 * The item view: exactly the fourteen documented keys.
 * @param {import('./item.mjs').Item} item
 * @returns {object}
 */
export function itemView(item) {
  return {
    item_id: item.item_id,
    name: item.name,
    category_id: item.category_id,
    serial: item.serial,
    status: item.status,
    cost_cents: item.cost_cents,
    salvage_cents: item.salvage_cents,
    in_service_date: item.in_service_date,
    method: item.method,
    useful_life_months: item.useful_life_months,
    quantity: stockTotal(item.stock),
    stock: stockView(item.stock),
    maintenance_cost_cents: item.maintenance_cost_cents,
    created_at: item.created_at,
  };
}

/**
 * Row of `list_items`.
 * @param {import('./item.mjs').Item} item
 * @returns {object}
 */
export function itemListRow(item) {
  return {
    item_id: item.item_id,
    name: item.name,
    category_id: item.category_id,
    status: item.status,
    quantity: stockTotal(item.stock),
    cost_cents: item.cost_cents,
  };
}

/**
 * Current maintenance session, or `null`.
 * @param {import('./item.mjs').Item} item
 * @returns {{ plan_id: string | null, started_at: string } | null}
 */
export function maintenanceSessionView(item) {
  if (item.session === null) {
    return null;
  }
  return { plan_id: item.session.plan_id, started_at: item.session.started_at };
}

/**
 * Stored disposal, or `null`.
 * @param {import('./item.mjs').Item} item
 * @returns {object | null}
 */
export function disposalView(item) {
  if (item.disposal === null) {
    return null;
  }
  const { date, proceeds_cents, book_value_cents, gain_cents } = item.disposal;
  return { date, proceeds_cents, book_value_cents, gain_cents };
}

/**
 * Line of a fleet valuation: the per-item part of `valuation.items`.
 * @param {import('./item.mjs').Item} item
 * @param {import('./valuation-rules.mjs').Valuation} valuation
 * @returns {object}
 */
export function itemValueLine(item, valuation) {
  return {
    item_id: item.item_id,
    name: item.name,
    category_id: item.category_id,
    in_service_date: item.in_service_date,
    method: item.method,
    cost_cents: item.cost_cents,
    accumulated_cents: valuation.accumulated_cents,
    book_value_cents: valuation.book_value_cents,
  };
}
