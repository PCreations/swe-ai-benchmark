import { DEFERRED, DIGEST_PENDING } from '../catalog/delivery-states.mjs';
import { CHANNELS, CATEGORIES } from '../catalog/vocabulary.mjs';
import { byNumber, byFixedWidthText, thenBy } from '../shared/ordering.mjs';
import { compareByCodePoint } from '../shared/text-units.mjs';

/**
 * Pure scheduler of `flush` (§6.3). It does not change anything: it lists
 * the deferred deliveries to release and the digest groups to form, both
 * in the documented order.
 *
 * @typedef {{ notification: Notification, delivery: Delivery }} DueDelivery
 * @typedef {{ recipient: string, category: string, releaseAt: string, members: DueDelivery[] }} DigestGroup
 * @typedef {{ released: DueDelivery[], groups: DigestGroup[] }} FlushPlan
 */

const RELEASE_ORDER = thenBy(
  byFixedWidthText((due) => due.delivery.release_at),
  byNumber((due) => due.notification.seq),
  byNumber((due) => CHANNELS.rank(due.delivery.channel)),
);

const GROUP_ORDER = thenBy(
  byFixedWidthText((group) => group.releaseAt),
  (left, right) => compareByCodePoint(left.recipient, right.recipient),
  byNumber((group) => CATEGORIES.rank(group.category)),
);

/**
 * @param {Iterable<Notification>} notifications in seq order
 * @param {string} at instant of the flush
 * @returns {FlushPlan}
 */
export function planFlush(notifications, at) {
  const released = [];
  const pending = [];
  for (const notification of notifications) {
    for (const delivery of notification.deliveries) {
      if (delivery.release_at === null || delivery.release_at > at) continue;
      if (delivery.status === DEFERRED) released.push({ notification, delivery });
      if (delivery.status === DIGEST_PENDING) pending.push({ notification, delivery });
    }
  }
  return { released: released.sort(RELEASE_ORDER), groups: groupForDigests(pending).sort(GROUP_ORDER) };
}

/**
 * Groups due digest deliveries by (recipient, category, release instant);
 * members keep the seq order of the input.
 * @param {readonly DueDelivery[]} pending
 * @returns {DigestGroup[]}
 */
export function groupForDigests(pending) {
  const groups = new Map();
  for (const due of pending) {
    const { recipient, category } = due.notification;
    const key = JSON.stringify([recipient, category, due.delivery.release_at]);
    if (!groups.has(key)) groups.set(key, { recipient, category, releaseAt: due.delivery.release_at, members: [] });
    groups.get(key).members.push(due);
  }
  return [...groups.values()];
}
