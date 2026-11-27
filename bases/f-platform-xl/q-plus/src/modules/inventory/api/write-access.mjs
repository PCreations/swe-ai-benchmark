import { executeInventoryOperation } from '../application/operation-registry.mjs';

/**
 * Write accesses used by dependent modules (doc §9.1).
 *
 * `createCategory`, `createItem` and `recordMovement` behave exactly like
 * the corresponding operations, with the caller's request instant. `dryRun`
 * runs a sequence of such writes and then restores the state exactly.
 */

/**
 * @param {import('../state/inventory-store.mjs').InventoryStore} store
 * @returns {{
 *   createCategory: (args: object, at: string) => object,
 *   createItem: (args: object, at: string) => object,
 *   recordMovement: (args: object, at: string) => object,
 *   dryRun: <T>(fn: () => T) => T,
 * }}
 */
export function buildWriteAccess(store) {
  return {
    createCategory: (args, at) => executeInventoryOperation(store, 'create_category', args, at),
    createItem: (args, at) => executeInventoryOperation(store, 'create_item', args, at),
    recordMovement: (args, at) => executeInventoryOperation(store, 'record_movement', args, at),
    dryRun: (fn) => store.withRollback(fn),
  };
}
