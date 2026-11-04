import { SENT, DIGESTED, CANCELLED } from '../../catalog/delivery-states.mjs';

/**
 * Delivery of a notification on one channel (§3.3). It always has seven
 * fields: channel, status, subject, body, release_at, digest_id, read_at.
 * Transitions happen only through `flush`, `cancel` and `mark_read`.
 *
 * @typedef {object} Delivery
 * @property {string} channel
 * @property {string} status
 * @property {string|null} subject
 * @property {string} body
 * @property {string|null} release_at
 * @property {string|null} digest_id
 * @property {string|null} read_at
 */

/**
 * @param {string} channel
 * @param {{ subject: string|null, body: string }} content adapted to the channel
 * @param {{ status: string, release_at: string|null }} plan
 * @returns {Delivery}
 */
export function createDelivery(channel, content, plan) {
  return {
    channel,
    status: plan.status,
    subject: content.subject,
    body: content.body,
    release_at: plan.release_at,
    digest_id: null,
    read_at: null,
  };
}

/**
 * `deferred` → `sent` (the release instant is kept).
 * @param {Delivery} delivery
 */
export function releaseDelivery(delivery) {
  delivery.status = SENT;
}

/**
 * `digest_pending` → `digested`, with the digest that included it.
 * @param {Delivery} delivery
 * @param {string} digestId
 */
export function digestDelivery(delivery, digestId) {
  delivery.status = DIGESTED;
  delivery.digest_id = digestId;
}

/**
 * `deferred`/`digest_pending` → `cancelled` (the release instant is kept).
 * @param {Delivery} delivery
 */
export function cancelDelivery(delivery) {
  delivery.status = CANCELLED;
}

/**
 * Sets `read_at` once; answers whether it was just set.
 * @param {Delivery} delivery
 * @param {string} at
 * @returns {boolean}
 */
export function markDeliveryRead(delivery, at) {
  if (delivery.read_at !== null) return false;
  delivery.read_at = at;
  return true;
}
