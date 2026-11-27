import { bindUseCase } from './operation-runner.mjs';
import { defineSetting } from './definitions/define-setting.mjs';
import { redefineSetting } from './definitions/redefine-setting.mjs';
import { getDefinition } from './definitions/get-definition.mjs';
import { listDefinitions } from './definitions/list-definitions.mjs';
import { setOverride } from './overrides/set-override.mjs';
import { unsetOverride } from './overrides/unset-override.mjs';
import { setLock } from './overrides/set-lock.mjs';
import { resolveOneSetting } from './queries/resolve-setting.mjs';
import { resolveAllSettings } from './queries/resolve-all.mjs';
import { queryHistory } from './queries/history-query.mjs';
import { defineFlag } from './flags/define-flag.mjs';
import { updateFlag } from './flags/update-flag.mjs';
import { getFlag, listFlags, evaluateFlag } from './flags/flag-queries.mjs';

/**
 * Table of the documented operations (§7), mapping each operation name to
 * its use case.
 */
export const SETTINGS_OPERATIONS = Object.freeze({
  'settings.define': defineSetting,
  'settings.redefine': redefineSetting,
  'settings.get_definition': getDefinition,
  'settings.list_definitions': listDefinitions,
  'settings.set': setOverride,
  'settings.unset': unsetOverride,
  'settings.set_lock': setLock,
  'settings.resolve': resolveOneSetting,
  'settings.resolve_all': resolveAllSettings,
  'settings.history': queryHistory,
  'settings.define_flag': defineFlag,
  'settings.update_flag': updateFlag,
  'settings.get_flag': getFlag,
  'settings.list_flags': listFlags,
  'settings.evaluate_flag': evaluateFlag,
});

/**
 * Builds the handler map bound to a context.
 * @param {SettingsContext} context
 * @returns {Record<string, SettingsHandler>}
 */
export function buildSettingsHandlers(context) {
  const handlers = {};
  for (const [operation, useCase] of Object.entries(SETTINGS_OPERATIONS)) {
    handlers[operation] = bindUseCase(context, useCase);
  }
  return handlers;
}
