import { copyJson } from '../shared/json-copy.mjs';

/**
 * Preference view (§7): `{ recipient, locale, utc_offset_minutes,
 * quiet_hours, digest_hour, categories, customized }`.
 *
 * @param {Preferences} preferences
 * @returns {Record<string, unknown>}
 */
export function toPreferenceView(preferences) {
  return {
    recipient: preferences.recipient,
    locale: preferences.locale,
    utc_offset_minutes: preferences.utc_offset_minutes,
    quiet_hours: copyJson(preferences.quiet_hours),
    digest_hour: preferences.digest_hour,
    categories: preferences.categories.map((entry) => ({
      category: entry.category,
      channels: [...entry.channels],
      digest: entry.digest,
    })),
    customized: preferences.customized,
  };
}
