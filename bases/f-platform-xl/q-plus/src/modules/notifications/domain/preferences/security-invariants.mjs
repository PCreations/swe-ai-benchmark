import { SECURITY_CATEGORY, EMAIL_CHANNEL, IMMEDIATE_DIGEST } from '../../catalog/vocabulary.mjs';
import { categoryPreference } from './default-preferences.mjs';

/**
 * Invariants of the `security` category (§3.2), checked on the preferences
 * that result from `set_preferences`: its channels always contain `email`
 * and its digest mode is always `immediate`.
 */

/**
 * @param {Preferences} preferences
 * @returns {boolean}
 */
export function respectsSecurityInvariants(preferences) {
  const security = categoryPreference(preferences, SECURITY_CATEGORY);
  return security.channels.includes(EMAIL_CHANNEL) && security.digest === IMMEDIATE_DIGEST;
}
