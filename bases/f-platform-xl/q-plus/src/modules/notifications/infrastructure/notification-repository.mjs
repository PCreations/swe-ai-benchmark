import { OrgNotifications } from '../domain/org-notifications.mjs';

/**
 * In-memory repository of the organisations. An unknown organisation is
 * read as a fresh detached aggregate, attached only by a successful write.
 */
export class NotificationRepository {
  /**
   * @param {Map<string, OrgNotifications>} [organisations]
   */
  constructor(organisations = new Map()) {
    this.organisations = organisations;
  }

  /**
   * @param {string} org
   * @returns {OrgNotifications}
   */
  load(org) {
    return this.organisations.get(org) ?? new OrgNotifications();
  }

  /**
   * @param {string} org
   * @param {OrgNotifications} state
   */
  store(org, state) {
    this.organisations.set(org, state);
  }

  /**
   * @returns {IterableIterator<[string, OrgNotifications]>}
   */
  entries() {
    return this.organisations.entries();
  }
}
