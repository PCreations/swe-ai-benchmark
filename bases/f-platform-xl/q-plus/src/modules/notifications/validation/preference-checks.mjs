import { CATEGORIES, CHANNELS, DIGEST_MODES } from '../catalog/vocabulary.mjs';
import { mandatory, objectOf } from './argument-shape.mjs';
import { LIMITS } from './lexical-rules.mjs';
import { distinctListOf, isClock } from './value-checks.mjs';

/**
 * Shapes of the sub-objects of `set_preferences` (§7.6).
 */

/**
 * Offset in minutes: −720 to 840, multiple of 15.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isUtcOffset(value) {
  return Number.isInteger(value)
    && value >= LIMITS.minOffset
    && value <= LIMITS.maxOffset
    && value % LIMITS.offsetStep === 0;
}

const QUIET_HOURS_SHAPE = Object.freeze({
  start: mandatory(isClock),
  end: mandatory(isClock),
});

/**
 * `{ start, end }` with `start ≠ end`.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isQuietHours(value) {
  return objectOf(QUIET_HOURS_SHAPE)(value) && value.start !== value.end;
}

const CATEGORY_ENTRY_SHAPE = Object.freeze({
  category: mandatory(CATEGORIES.has),
  channels: mandatory(distinctListOf(CHANNELS.has, 0, LIMITS.maxChannels)),
  digest: mandatory(DIGEST_MODES.has),
});

/**
 * 0 to 5 category entries, without duplicate category.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isCategoryEntryList(value) {
  if (!Array.isArray(value) || value.length > LIMITS.maxCategoryEntries) return false;
  if (!value.every(objectOf(CATEGORY_ENTRY_SHAPE))) return false;
  return new Set(value.map((entry) => entry.category)).size === value.length;
}
