/**
 * Views of notifications and deliveries (§7).
 */

/**
 * The seven fields of a delivery, in order.
 * @param {Delivery} delivery
 * @returns {Record<string, unknown>}
 */
export function toDeliveryView(delivery) {
  return {
    channel: delivery.channel,
    status: delivery.status,
    subject: delivery.subject,
    body: delivery.body,
    release_at: delivery.release_at,
    digest_id: delivery.digest_id,
    read_at: delivery.read_at,
  };
}

/**
 * Notification view; `seq` is never returned.
 * @param {Notification} notification
 * @returns {Record<string, unknown>}
 */
export function toNotificationView(notification) {
  return {
    notification_id: notification.notification_id,
    recipient: notification.recipient,
    template_id: notification.template_id,
    template_version: notification.template_version,
    category: notification.category,
    locale: notification.locale,
    fallback: notification.fallback,
    created_at: notification.created_at,
    subject: notification.subject,
    body: notification.body,
    deliveries: notification.deliveries.map(toDeliveryView),
  };
}

/**
 * Item of `list_notifications`.
 * @param {Notification} notification
 * @returns {Record<string, unknown>}
 */
export function toNotificationListItem(notification) {
  return {
    notification_id: notification.notification_id,
    recipient: notification.recipient,
    template_id: notification.template_id,
    category: notification.category,
    created_at: notification.created_at,
    deliveries: notification.deliveries.map(({ channel, status }) => ({ channel, status })),
  };
}
