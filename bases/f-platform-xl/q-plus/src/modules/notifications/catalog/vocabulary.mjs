import { canonicalList } from './canonical-list.mjs';

/**
 * Closed vocabularies of the module (§2.2), each in its canonical order.
 */

/** Supported languages. */
export const LOCALES = canonicalList(['fr', 'en', 'de', 'es', 'it', 'pt']);

/** Notification categories. */
export const CATEGORIES = canonicalList(['account', 'billing', 'security', 'activity', 'marketing']);

/** Delivery channels. */
export const CHANNELS = canonicalList(['email', 'sms', 'push', 'inapp']);

/** Digest modes of a category. */
export const DIGEST_MODES = canonicalList(['immediate', 'hourly', 'daily']);

/** Delivery states. */
export const STATUSES = canonicalList(['sent', 'deferred', 'digest_pending', 'digested', 'cancelled']);

/** Named members used by the business rules. */
export const SECURITY_CATEGORY = 'security';
export const EMAIL_CHANNEL = 'email';
export const SMS_CHANNEL = 'sms';
export const PUSH_CHANNEL = 'push';
export const INAPP_CHANNEL = 'inapp';
export const IMMEDIATE_DIGEST = 'immediate';
export const HOURLY_DIGEST = 'hourly';
