import { failedPrecondition } from '../../errors/notification-error.mjs';
import { requireShape } from '../../validation/argument-shape.mjs';
import { NOTIFICATION_REF_SHAPE } from '../../validation/schemas/delivery-schemas.mjs';
import { inappDelivery, cancellableDeliveries } from '../../domain/sending/notification.mjs';
import { markDeliveryRead, cancelDelivery } from '../../domain/sending/delivery.mjs';
import { success } from '../../format/envelopes.mjs';
import { persistOrg } from '../service-context.mjs';
import { notificationOrNotFound } from '../lookups.mjs';

/**
 * Commands on the deliveries of an existing notification (§7.12, §7.13).
 */

/**
 * `notifications.mark_read`: sets `read_at` of the inapp delivery once.
 * Controls: INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION (no inapp).
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function markRead(context, rawArgs, request) {
  const args = requireShape(rawArgs, NOTIFICATION_REF_SHAPE);
  const state = context.repository.load(args.org);
  const notification = notificationOrNotFound(state, args.notification_id);
  const delivery = inappDelivery(notification);
  if (delivery === undefined) throw failedPrecondition('no inapp delivery');
  const changed = markDeliveryRead(delivery, request.at);
  if (changed) persistOrg(context, args.org, state);
  return success({ notification_id: notification.notification_id, read_at: delivery.read_at, changed });
}

/**
 * `notifications.cancel`: every deferred or digest-pending delivery becomes
 * cancelled. Controls: INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION
 * (nothing to cancel).
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function cancelNotification(context, rawArgs) {
  const args = requireShape(rawArgs, NOTIFICATION_REF_SHAPE);
  const state = context.repository.load(args.org);
  const notification = notificationOrNotFound(state, args.notification_id);
  const targets = cancellableDeliveries(notification);
  if (targets.length === 0) throw failedPrecondition('nothing to cancel');
  for (const delivery of targets) cancelDelivery(delivery);
  persistOrg(context, args.org, state);
  return success({ notification_id: notification.notification_id, cancelled: targets.map((d) => d.channel) });
}
