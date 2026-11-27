import { CATEGORIES, IMMEDIATE_DIGEST } from '../../catalog/vocabulary.mjs';

/**
 * Default preferences of a recipient never configured (§3.2).
 *
 * @typedef {{ category: string, channels: string[], digest: string }} CategoryPreference
 * @typedef {object} Preferences
 * @property {string} recipient
 * @property {string|null} locale
 * @property {number} utc_offset_minutes
 * @property {{ start: string, end: string }|null} quiet_hours
 * @property {number} digest_hour
 * @property {CategoryPreference[]} categories five entries, canonical order
 * @property {boolean} customized
 */

/** Default channels per category; marketing needs an explicit opt-in. */
export const DEFAULT_CHANNELS = Object.freeze({
  account: Object.freeze(['email', 'inapp']),
  billing: Object.freeze(['email', 'inapp']),
  security: Object.freeze(['email', 'sms']),
  activity: Object.freeze(['push', 'inapp']),
  marketing: Object.freeze([]),
});

/** Default local hour of the daily digest. */
export const DEFAULT_DIGEST_HOUR = 8;

/**
 * @param {string} recipient
 * @returns {Preferences}
 */
export function defaultPreferences(recipient) {
  return {
    recipient,
    locale: null,
    utc_offset_minutes: 0,
    quiet_hours: null,
    digest_hour: DEFAULT_DIGEST_HOUR,
    categories: CATEGORIES.values.map((category) => ({
      category,
      channels: [...DEFAULT_CHANNELS[category]],
      digest: IMMEDIATE_DIGEST,
    })),
    customized: false,
  };
}

/**
 * Entry of a category in a set of preferences.
 * @param {Preferences} preferences
 * @param {string} category
 * @returns {CategoryPreference}
 */
export function categoryPreference(preferences, category) {
  return preferences.categories.find((entry) => entry.category === category);
}
