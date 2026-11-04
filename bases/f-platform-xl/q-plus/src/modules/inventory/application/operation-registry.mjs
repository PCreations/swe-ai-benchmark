import { runInventoryOperation } from '../errors/operation-error.mjs';
import { createCategoryOperation, listCategoriesOperation } from './category-operations.mjs';
import { createItemOperation } from './create-item-operation.mjs';
import { disposeItemOperation } from './dispose-item-operation.mjs';
import { getItemOperation, listItemsOperation } from './item-read-operations.mjs';
import { listDueMaintenanceOperation, scheduleMaintenanceOperation } from './maintenance-plan-operations.mjs';
import { completeMaintenanceOperation, startMaintenanceOperation } from './maintenance-session-operations.mjs';
import { listMovementsOperation } from './movement-queries.mjs';
import { recordMovementOperation } from './record-movement-operation.mjs';
import { updateItemOperation } from './update-item-operation.mjs';
import { depreciationScheduleOperation, valuationOperation } from './valuation-operations.mjs';

/**
 * The fifteen documented operations, keyed by their verb (doc §5).
 * Each operation has the signature `(store, args, at) => response`.
 */
export const INVENTORY_OPERATIONS = Object.freeze({
  create_category: createCategoryOperation,
  list_categories: listCategoriesOperation,
  create_item: createItemOperation,
  get_item: getItemOperation,
  update_item: updateItemOperation,
  list_items: listItemsOperation,
  record_movement: recordMovementOperation,
  list_movements: listMovementsOperation,
  schedule_maintenance: scheduleMaintenanceOperation,
  start_maintenance: startMaintenanceOperation,
  complete_maintenance: completeMaintenanceOperation,
  list_due_maintenance: listDueMaintenanceOperation,
  depreciation_schedule: depreciationScheduleOperation,
  valuation: valuationOperation,
  dispose_item: disposeItemOperation,
});

/**
 * Runs one operation by verb, converting a raised control failure into the
 * failure envelope.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @param {string} verb
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function executeInventoryOperation(store, verb, args, at) {
  return runInventoryOperation(() => INVENTORY_OPERATIONS[verb](store, args, at));
}

/**
 * Protocol handlers `inventory.<verb>` bound to a store.
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @returns {Record<string, (args: unknown, request: { at: string }) => object>}
 */
export function buildInventoryHandlers(store) {
  const handlers = {};
  for (const verb of Object.keys(INVENTORY_OPERATIONS)) {
    handlers[`inventory.${verb}`] = (args, request) => executeInventoryOperation(store, verb, args, request.at);
  }
  return handlers;
}
