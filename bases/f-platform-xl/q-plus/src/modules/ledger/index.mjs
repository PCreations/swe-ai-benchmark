/**
 * Entry point of the `ledger` module: double-entry general ledger per organisation.
 * No dependency on other modules.
 */
import { createLedgerReadApi } from './api/read-api.mjs';
import { LEDGER_MODULE_ID, buildLedgerHandlers } from './handlers/handler-table.mjs';
import { decodeLedgerStore, encodeLedgerStore } from './persistence/snapshot-codec.mjs';

/**
 * Creates the module instance.
 * @param {{initialState?: unknown, markDirty: () => void, resolveModule?: (id: string) => object}} context
 * @returns {{id: string, handlers: object, snapshot: () => object, api: object}}
 */
export function createModule(context) {
  const store = decodeLedgerStore(context.initialState);
  const runtime = { store, markDirty: () => context.markDirty() };
  return {
    id: LEDGER_MODULE_ID,
    handlers: buildLedgerHandlers(runtime),
    snapshot: () => encodeLedgerStore(store),
    api: createLedgerReadApi(store),
  };
}
