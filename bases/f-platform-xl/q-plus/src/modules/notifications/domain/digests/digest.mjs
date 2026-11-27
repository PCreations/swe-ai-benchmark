import { truncateText, firstLineOf } from '../../shared/text-units.mjs';
import { digestSubject } from '../../i18n/digest-phrases.mjs';

/**
 * Digest (§3.4, §6.4): groups the pending email deliveries of one
 * recipient, category and release instant.
 *
 * @typedef {object} Digest
 * @property {string} digest_id
 * @property {string} recipient
 * @property {string} category
 * @property {string} locale
 * @property {string} release_at
 * @property {string} created_at
 * @property {number} count
 * @property {string[]} notification_ids
 * @property {string} subject
 * @property {string} body
 */

/** Prefix of digest identifiers. */
export const DIGEST_ID_PREFIX = 'DG-';

/** Length of the first body line used when a subject is empty. */
export const DIGEST_LINE_LIMIT = 60;

/**
 * `DG-` followed by the counter on at least six digits.
 * @param {number} number
 * @returns {string}
 */
export function formatDigestId(number) {
  return DIGEST_ID_PREFIX + String(number).padStart(6, '0');
}

/**
 * Line of a notification in a digest body.
 * @param {Notification} notification
 * @returns {string}
 */
export function digestLine(notification) {
  const label = notification.subject !== ''
    ? notification.subject
    : truncateText(firstLineOf(notification.body), DIGEST_LINE_LIMIT);
  return `- ${label}`;
}

/**
 * @param {{ digestId: string, recipient: string, category: string, releaseAt: string, at: string,
 *   notifications: readonly Notification[] }} input notifications ordered by seq
 * @returns {Digest}
 */
export function composeDigest(input) {
  const locale = input.notifications[0].locale;
  const count = input.notifications.length;
  return {
    digest_id: input.digestId,
    recipient: input.recipient,
    category: input.category,
    locale,
    release_at: input.releaseAt,
    created_at: input.at,
    count,
    notification_ids: input.notifications.map((notification) => notification.notification_id),
    subject: digestSubject(locale, count),
    body: input.notifications.map(digestLine).join('\n'),
  };
}
