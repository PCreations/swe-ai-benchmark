/**
 * Programmatic API offered to other modules through
 * `context.resolveModule('settings')`. It exposes the read operations only,
 * with the same arguments and responses as the documented handlers, so
 * that a dependent module can resolve configuration and evaluate flags
 * without writing anything.
 */

/**
 * @param {Record<string, SettingsHandler>} handlers
 * @returns {Readonly<Record<string, (args: object) => Record<string, unknown>>>}
 */
export function buildSettingsApi(handlers) {
  const read = (operation) => (args) => handlers[operation](args, { at: '' });
  return Object.freeze({
    getDefinition: read('settings.get_definition'),
    listDefinitions: read('settings.list_definitions'),
    resolve: read('settings.resolve'),
    resolveAll: read('settings.resolve_all'),
    getFlag: read('settings.get_flag'),
    listFlags: read('settings.list_flags'),
    evaluateFlag: read('settings.evaluate_flag'),
  });
}
