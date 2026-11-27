import { isCancellable } from '../../catalog/delivery-states.mjs';
import { INAPP_CHANNEL } from '../../catalog/vocabulary.mjs';

/**
 * Notification (§3.3): created by `send`, with its rendering and one
 * delivery per enabled channel in canonical channel order. `seq` is
 * internal and only surfaces as a pagination cursor.
 *
 * @typedef {object} Notification
 * @property {string} notification_id
 * @property {number} seq
 * @property {string} recipient
 * @property {string} template_id
 * @property {number} template_version
 * @property {string} category
 * @property {string} locale
 * @property {boolean} fallback
 * @property {string} created_at
 * @property {string} subject
 * @property {string} body
 * @property {Delivery[]} deliveries
 */

/**
 * @param {Omit<Notification, 'deliveries'>} header
 * @param {Delivery[]} deliveries
 * @returns {Notification}
 */
export function createNotification(header, deliveries) {
  return { ...header, deliveries };
}

/**
 * @param {Notification} notification
 * @returns {Delivery|undefined}
 */
export function inappDelivery(notification) {
  return notification.deliveries.find((delivery) => delivery.channel === INAPP_CHANNEL);
}

/**
 * Deliveries that `cancel` would change.
 * @param {Notification} notification
 * @returns {Delivery[]}
 */
export function cancellableDeliveries(notification) {
  return notification.deliveries.filter((delivery) => isCancellable(delivery.status));
}

/**
 * Tells whether at least one delivery has a status.
 * @param {Notification} notification
 * @param {string} status
 * @returns {boolean}
 */
export function hasDeliveryInStatus(notification, status) {
  return notification.deliveries.some((delivery) => delivery.status === status);
}
