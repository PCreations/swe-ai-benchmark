import { defaultPreferences } from './preferences/default-preferences.mjs';

/**
 * Aggregate of one organisation: templates, preferences, notifications (in
 * seq order), digests and the two counters (`seq` and `DG-`).
 */
export class OrgNotifications {
  constructor() {
    /** @type {Map<string, Template>} */
    this.templates = new Map();
    /** @type {Map<string, Preferences>} */
    this.preferences = new Map();
    /** @type {Map<string, Notification>} insertion order is seq order */
    this.notifications = new Map();
    /** @type {Map<string, Digest>} */
    this.digests = new Map();
    this.lastSeq = 0;
    this.lastDigestNumber = 0;
  }

  /**
   * Stored preferences, or the defaults (not stored).
   * @param {string} recipient
   * @returns {Preferences}
   */
  preferencesOf(recipient) {
    return this.preferences.get(recipient) ?? defaultPreferences(recipient);
  }

  /**
   * Next notification sequence number (consumed).
   * @returns {number}
   */
  nextSeq() {
    this.lastSeq += 1;
    return this.lastSeq;
  }

  /**
   * Next digest number (consumed).
   * @returns {number}
   */
  nextDigestNumber() {
    this.lastDigestNumber += 1;
    return this.lastDigestNumber;
  }
}
