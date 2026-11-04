import { toHandler } from './operation-boundary.mjs';
import { upsertTemplate } from './templates/upsert-template.mjs';
import { getTemplate, listTemplates } from './templates/template-queries.mjs';
import { archiveTemplate } from './templates/archive-template.mjs';
import { previewTemplate } from './templates/preview-template.mjs';
import { setPreferences, getPreferences } from './preferences/preference-services.mjs';
import { sendNotification } from './notifications/send-notification.mjs';
import { flushDeliveries } from './notifications/flush-deliveries.mjs';
import { getNotification, listNotifications, getDigest } from './notifications/notification-queries.mjs';
import { markRead, cancelNotification } from './notifications/delivery-commands.mjs';

/**
 * Documented operations (§7) and their use cases.
 */
export const NOTIFICATION_OPERATIONS = Object.freeze({
  'notifications.upsert_template': upsertTemplate,
  'notifications.get_template': getTemplate,
  'notifications.list_templates': listTemplates,
  'notifications.archive_template': archiveTemplate,
  'notifications.preview': previewTemplate,
  'notifications.set_preferences': setPreferences,
  'notifications.get_preferences': getPreferences,
  'notifications.send': sendNotification,
  'notifications.flush': flushDeliveries,
  'notifications.get_notification': getNotification,
  'notifications.list_notifications': listNotifications,
  'notifications.mark_read': markRead,
  'notifications.cancel': cancelNotification,
  'notifications.get_digest': getDigest,
});

/**
 * @param {ServiceContext} context
 * @returns {Record<string, NotificationHandler>}
 */
export function buildNotificationHandlers(context) {
  const handlers = {};
  for (const [operation, useCase] of Object.entries(NOTIFICATION_OPERATIONS)) {
    handlers[operation] = toHandler(context, useCase);
  }
  return handlers;
}
