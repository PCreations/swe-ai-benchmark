/**
 * Entry point of the `support` module: support tickets and SLA measured in
 * business time. No dependency on other modules.
 */

import { buildSupportHandlers } from './application/handler-registry.mjs';
import { createSupportApi } from './application/reports-api.mjs';
import { SupportStore } from './state/support-store.mjs';

/**
 * @param {{ initialState?: unknown, markDirty: () => void, resolveModule?: Function }} context
 * @returns {{ id: string, handlers: object, snapshot: () => object, api: object }}
 */
export function createModule(context) {
  const store = new SupportStore(context.initialState);
  const markDirty = () => context.markDirty();
  return {
    id: 'support',
    handlers: buildSupportHandlers(store, markDirty),
    snapshot: () => store.snapshot(),
    api: createSupportApi(store),
  };
}
