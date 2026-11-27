/**
 * Entry point of the `audit` module: append-only, hash-chained audit log per organisation.
 * No dependency on other modules; the documentation defines no in-process interface, so `api`
 * is empty.
 */
import { AUDIT_MODULE_ID, buildAuditHandlers } from './handlers/audit-handlers.mjs';
import { decodeAuditStore, encodeAuditStore } from './persistence/log-codec.mjs';

/**
 * Creates the module instance.
 * @param {{initialState?: unknown, markDirty: () => void, resolveModule?: (id: string) => object}} context
 * @returns {{id: string, handlers: object, snapshot: () => object, api: object}}
 */
export function createModule(context) {
  const store = decodeAuditStore(context.initialState);
  const runtime = { store, markDirty: () => context.markDirty() };
  return {
    id: AUDIT_MODULE_ID,
    handlers: buildAuditHandlers(runtime),
    snapshot: () => encodeAuditStore(store),
    api: Object.freeze({}),
  };
}
