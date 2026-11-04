/**
 * Context shared by the use cases: the repository and the dirty marker of
 * the host application.
 *
 * @typedef {{ repository: SettingsRepository, markDirty: () => void }} SettingsContext
 */

/**
 * @param {SettingsRepository} repository
 * @param {(() => void)|undefined} markDirty
 * @returns {SettingsContext}
 */
export function createSettingsContext(repository, markDirty) {
  return Object.freeze({ repository, markDirty: markDirty ?? (() => {}) });
}

/**
 * Attaches the organisation aggregate and signals a write.
 * @param {SettingsContext} context
 * @param {string} org
 * @param {OrgSettings} state
 */
export function commitOrg(context, org, state) {
  context.repository.store(org, state);
  context.markDirty();
}
