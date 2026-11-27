import {
  SECURITY_CATEGORY, EMAIL_CHANNEL, SMS_CHANNEL, PUSH_CHANNEL, IMMEDIATE_DIGEST, HOURLY_DIGEST,
} from '../../catalog/vocabulary.mjs';
import { SENT, DEFERRED, DIGEST_PENDING } from '../../catalog/delivery-states.mjs';
import { instantToSeconds, secondsToInstant } from '../../time/utc-instant.mjs';
import { nextLocalHour, nextLocalTimeOfDay } from '../../time/local-clock.mjs';
import { isWithinQuietHours, clockToMinutes } from '../../time/quiet-hours.mjs';

/**
 * Initial state of each delivery created by `send` (§6.2), in order:
 *
 * 1. category `security` → `sent` on every channel;
 * 2. `email` with a non immediate digest → `digest_pending`;
 * 3. `sms`/`push` during quiet hours → `deferred`;
 * 4. otherwise `sent`.
 *
 * @typedef {{ status: string, release_at: string|null }} DeliveryPlan
 */

const QUIET_CHANNELS = Object.freeze([SMS_CHANNEL, PUSH_CHANNEL]);

/**
 * @param {{ channel: string, category: string, digest: string, preferences: Preferences, at: string }} input
 * @returns {DeliveryPlan}
 */
export function planDelivery(input) {
  if (input.category === SECURITY_CATEGORY) return sentPlan();
  const now = instantToSeconds(input.at);
  const offset = input.preferences.utc_offset_minutes;
  if (input.channel === EMAIL_CHANNEL && input.digest !== IMMEDIATE_DIGEST) {
    return { status: DIGEST_PENDING, release_at: secondsToInstant(digestRelease(input, now, offset)) };
  }
  if (isQuietChannelNow(input, now, offset)) {
    const end = clockToMinutes(input.preferences.quiet_hours.end);
    return { status: DEFERRED, release_at: secondsToInstant(nextLocalTimeOfDay(now, offset, end)) };
  }
  return sentPlan();
}

/**
 * @returns {DeliveryPlan}
 */
function sentPlan() {
  return { status: SENT, release_at: null };
}

/**
 * Release of a digest: next local full hour, or next local `digest_hour:00`.
 * @param {{ digest: string, preferences: Preferences }} input
 * @param {number} now
 * @param {number} offset
 * @returns {number}
 */
function digestRelease(input, now, offset) {
  if (input.digest === HOURLY_DIGEST) return nextLocalHour(now, offset);
  return nextLocalTimeOfDay(now, offset, input.preferences.digest_hour * 60);
}

/**
 * @param {{ channel: string, preferences: Preferences }} input
 * @param {number} now
 * @param {number} offset
 * @returns {boolean}
 */
function isQuietChannelNow(input, now, offset) {
  const quietHours = input.preferences.quiet_hours;
  if (!QUIET_CHANNELS.includes(input.channel) || quietHours === null) return false;
  return isWithinQuietHours(quietHours, now, offset);
}
