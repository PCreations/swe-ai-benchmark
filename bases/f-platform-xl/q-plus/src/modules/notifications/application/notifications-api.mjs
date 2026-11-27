/**
 * API offered to other modules through `context.resolveModule`. The
 * documentation declares no dependent module, so only side-effect free
 * operations are exposed, with the arguments and responses of the
 * documented handlers.
 *
 * @param {Record<string, NotificationHandler>} handlers
 * @returns {Readonly<Record<string, (args: object) => Record<string, unknown>>>}
 */
export function buildNotificationsApi(handlers) {
  const read = (operation) => (args) => handlers[operation](args, { at: '' });
  return Object.freeze({
    getTemplate: read('notifications.get_template'),
    listTemplates: read('notifications.list_templates'),
    preview: read('notifications.preview'),
    getPreferences: read('notifications.get_preferences'),
    getNotification: read('notifications.get_notification'),
    listNotifications: read('notifications.list_notifications'),
    getDigest: read('notifications.get_digest'),
  });
}
