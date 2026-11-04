import { optional, optionalOrNull } from '../argument-shape.mjs';
import { ARG } from '../field-catalog.mjs';
import { integerInRange } from '../value-checks.mjs';
import { LIMITS } from '../lexical-rules.mjs';
import { LOCALES } from '../../catalog/vocabulary.mjs';
import { isUtcOffset, isQuietHours, isCategoryEntryList } from '../preference-checks.mjs';

/**
 * Argument shapes of the preference operations (§7.6, §7.7). `locale` and
 * `quiet_hours` are the only fields of the module that accept `null`.
 */

/** `notifications.set_preferences` */
export const SET_PREFERENCES_SHAPE = Object.freeze({
  org: ARG.id,
  recipient: ARG.id,
  locale: optionalOrNull(LOCALES.has),
  utc_offset_minutes: optional(isUtcOffset),
  quiet_hours: optionalOrNull(isQuietHours),
  digest_hour: optional(integerInRange(0, LIMITS.maxDigestHour)),
  categories: optional(isCategoryEntryList),
});

/** `notifications.get_preferences` */
export const GET_PREFERENCES_SHAPE = Object.freeze({
  org: ARG.id,
  recipient: ARG.id,
});
