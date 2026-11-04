import { ARG } from '../field-catalog.mjs';

/**
 * Argument shapes of the sending, delivery and digest operations (§7.8 to
 * §7.14).
 */

/** `notifications.send` */
export const SEND_SHAPE = Object.freeze({
  org: ARG.id,
  notification_id: ARG.id,
  recipient: ARG.id,
  template_id: ARG.id,
  vars: ARG.vars,
  locale: ARG.optionalLocale,
});

/** `notifications.flush` */
export const FLUSH_SHAPE = Object.freeze({
  org: ARG.id,
});

/** `get_notification`, `mark_read` and `cancel` */
export const NOTIFICATION_REF_SHAPE = Object.freeze({
  org: ARG.id,
  notification_id: ARG.id,
});

/** `notifications.list_notifications` */
export const LIST_NOTIFICATIONS_SHAPE = Object.freeze({
  org: ARG.id,
  recipient: ARG.optionalId,
  category: ARG.optionalCategory,
  status: ARG.optionalStatus,
  cursor: ARG.optionalSequenceCursor,
  limit: ARG.optionalLimit,
});

/** `notifications.get_digest` */
export const GET_DIGEST_SHAPE = Object.freeze({
  org: ARG.id,
  digest_id: ARG.id,
});
