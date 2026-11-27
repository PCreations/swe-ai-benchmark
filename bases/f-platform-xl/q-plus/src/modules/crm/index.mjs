/**
 * Entry point of the `crm` module: companies, contacts, duplicates, merge, deal pipeline and
 * activities, partitioned by organisation. The module depends on no other module.
 */
import { buildCrmHandlers } from './application/handlers.mjs';
import { CrmStore } from './store/crm-store.mjs';

/** Identifier of the module. */
export const CRM_MODULE_ID = 'crm';

/**
 * Creates the module.
 * @param {{ initialState?: unknown, markDirty: () => void,
 *   resolveModule?: (id: string) => object }} context
 * @returns {{ id: string, handlers: object, snapshot: () => object, api: object }}
 */
export function createModule(context) {
  const store = CrmStore.fromSnapshot(context.initialState);
  return {
    id: CRM_MODULE_ID,
    handlers: buildCrmHandlers(store, () => context.markDirty()),
    snapshot: () => store.toSnapshot(),
    api: Object.freeze({}),
  };
}
