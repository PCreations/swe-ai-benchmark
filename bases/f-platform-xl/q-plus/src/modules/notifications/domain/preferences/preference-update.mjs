import { CHANNELS } from '../../catalog/vocabulary.mjs';
import { copyJson } from '../../shared/json-copy.mjs';

/**
 * Applies a `set_preferences` call (§7.6): each provided field replaces the
 * current value (`null` clears `locale` or `quiet_hours`), each category
 * entry replaces the channels and digest of its category, channels are put
 * back in canonical order and `customized` becomes `true`.
 */

/** Scalar fields copied as provided. */
const SCALAR_FIELDS = Object.freeze(['locale', 'utc_offset_minutes', 'quiet_hours', 'digest_hour']);

/**
 * @param {Preferences} current
 * @param {Record<string, any>} args validated arguments
 * @returns {Preferences} a new record
 */
export function applyPreferenceUpdate(current, args) {
  const next = copyJson(current);
  for (const field of SCALAR_FIELDS) {
    if (Object.hasOwn(args, field)) next[field] = copyJson(args[field]);
  }
  for (const entry of args.categories ?? []) replaceCategory(next, entry);
  next.customized = true;
  return next;
}

/**
 * @param {Preferences} preferences
 * @param {{ category: string, channels: string[], digest: string }} entry
 */
function replaceCategory(preferences, entry) {
  const target = preferences.categories.find((item) => item.category === entry.category);
  target.channels = CHANNELS.sort(entry.channels);
  target.digest = entry.digest;
}
