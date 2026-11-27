import { SettingsRepository } from './infrastructure/settings-repository.mjs';
import { encodeSettingsState, decodeSettingsState } from './infrastructure/state-codec.mjs';
import { createSettingsContext } from './application/settings-context.mjs';
import { buildSettingsHandlers } from './application/handler-table.mjs';
import { buildSettingsApi } from './application/settings-api.mjs';

/**
 * Entry point of the `settings` module: hierarchical settings and feature
 * flags. The module depends on no other module.
 *
 * @param {{ initialState?: unknown, markDirty?: () => void,
 *   resolveModule?: (id: string) => unknown }} context
 * @returns {{ id: string, handlers: Record<string, Function>, snapshot: () => unknown, api: object }}
 */
export function createModule(context) {
  const repository = new SettingsRepository(decodeSettingsState(context?.initialState));
  const handlers = buildSettingsHandlers(createSettingsContext(repository, context?.markDirty));
  return {
    id: 'settings',
    handlers,
    snapshot: () => encodeSettingsState(repository.entries()),
    api: buildSettingsApi(handlers),
  };
}
