import { buildReadAccess } from './api/read-access.mjs';
import { buildWriteAccess } from './api/write-access.mjs';
import { buildInventoryHandlers } from './application/operation-registry.mjs';
import { InventoryStore } from './state/inventory-store.mjs';

/**
 * Module `inventory`: equipment register, stock movements, maintenance and
 * depreciation (docs/modules/inventory.md). It depends on no other module.
 *
 * @param {object} context
 * @param {object | undefined} context.initialState snapshot read back, or undefined
 * @param {() => void} context.markDirty to call after every write
 * @returns {{ id: string, handlers: object, snapshot: () => object, api: object }}
 */
export function createModule(context) {
  const store = new InventoryStore(context.initialState, () => context.markDirty());
  return {
    id: 'inventory',
    handlers: buildInventoryHandlers(store),
    snapshot: () => store.snapshot(),
    api: { ...buildWriteAccess(store), ...buildReadAccess(store) },
  };
}
