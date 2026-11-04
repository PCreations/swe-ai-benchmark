import { buildImportsHandlers } from './application/imports-registry.mjs';
import { InventoryGateway } from './processing/inventory-gateway.mjs';
import { ImportsStore } from './state/imports-store.mjs';

/**
 * Module `imports`: CSV import into inventory (docs/modules/imports.md).
 * Depends on `inventory`, reached through `context.resolveModule`.
 *
 * @param {object} context
 * @param {object | undefined} context.initialState
 * @param {() => void} context.markDirty
 * @param {(id: string) => object} context.resolveModule
 * @returns {{ id: string, handlers: object, snapshot: () => object, api: object }}
 */
export function createModule(context) {
  const store = new ImportsStore(context.initialState, () => context.markDirty());
  const gateway = new InventoryGateway((id) => context.resolveModule(id));
  return {
    id: 'imports',
    handlers: buildImportsHandlers({ store, gateway }),
    snapshot: () => store.snapshot(),
    api: {},
  };
}
