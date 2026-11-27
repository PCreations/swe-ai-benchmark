import { requireShape } from '../../validation/argument-shape.mjs';
import {
  NOTIFICATION_REF_SHAPE, LIST_NOTIFICATIONS_SHAPE, GET_DIGEST_SHAPE,
} from '../../validation/schemas/delivery-schemas.mjs';
import { hasDeliveryInStatus } from '../../domain/sending/notification.mjs';
import { success } from '../../format/envelopes.mjs';
import { toNotificationView, toNotificationListItem } from '../../format/notification-views.mjs';
import { toDigestView } from '../../format/digest-views.mjs';
import { notificationOrNotFound, digestOrNotFound } from '../lookups.mjs';
import { cutPage } from '../page-cutter.mjs';

/**
 * Read-only operations on notifications and digests (§7.10, §7.11, §7.14).
 */

/**
 * `notifications.get_notification`. Controls: INVALID_ARGUMENT, NOT_FOUND.
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function getNotification(context, rawArgs) {
  const args = requireShape(rawArgs, NOTIFICATION_REF_SHAPE);
  const state = context.repository.load(args.org);
  return success(toNotificationView(notificationOrNotFound(state, args.notification_id)));
}

/**
 * `notifications.list_notifications`: conjunction of filters, `seq` order,
 * decimal `seq` cursor.
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function listNotifications(context, rawArgs) {
  const args = requireShape(rawArgs, LIST_NOTIFICATIONS_SHAPE);
  const state = context.repository.load(args.org);
  const after = args.cursor === undefined ? 0 : Number(args.cursor);
  const matching = [...state.notifications.values()].filter((notification) => (
    notification.seq > after && matchesListFilters(notification, args)
  ));
  const page = cutPage(matching, args.limit, (notification) => String(notification.seq));
  return success({ items: page.items.map(toNotificationListItem), next_cursor: page.next_cursor });
}

/**
 * @param {Notification} notification
 * @param {{ recipient?: string, category?: string, status?: string }} filters
 * @returns {boolean}
 */
function matchesListFilters(notification, filters) {
  if (filters.recipient !== undefined && notification.recipient !== filters.recipient) return false;
  if (filters.category !== undefined && notification.category !== filters.category) return false;
  return filters.status === undefined || hasDeliveryInStatus(notification, filters.status);
}

/**
 * `notifications.get_digest`. Controls: INVALID_ARGUMENT, NOT_FOUND.
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function getDigest(context, rawArgs) {
  const args = requireShape(rawArgs, GET_DIGEST_SHAPE);
  const state = context.repository.load(args.org);
  return success(toDigestView(digestOrNotFound(state, args.digest_id)));
}
