import { OrgSettings } from '../domain/org-settings.mjs';

/**
 * In-memory repository of the organisations.
 *
 * Reading an unknown organisation yields a fresh, detached aggregate, so
 * that reads and failed writes never create anything. A use case attaches
 * the aggregate with {@link SettingsRepository#store} once all its controls
 * passed.
 */
export class SettingsRepository {
  /**
   * @param {Map<string, OrgSettings>} [organisations]
   */
  constructor(organisations = new Map()) {
    /** @type {Map<string, OrgSettings>} */
    this.organisations = organisations;
  }

  /**
   * @param {string} org
   * @returns {OrgSettings}
   */
  load(org) {
    return this.organisations.get(org) ?? new OrgSettings();
  }

  /**
   * @param {string} org
   * @param {OrgSettings} state
   */
  store(org, state) {
    this.organisations.set(org, state);
  }

  /**
   * Organisations in insertion order, for the snapshot.
   * @returns {IterableIterator<[string, OrgSettings]>}
   */
  entries() {
    return this.organisations.entries();
  }
}
