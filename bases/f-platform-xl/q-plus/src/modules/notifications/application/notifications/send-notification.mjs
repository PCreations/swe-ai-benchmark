import { alreadyExists, failedPrecondition } from '../../errors/notification-error.mjs';
import { requireShape } from '../../validation/argument-shape.mjs';
import { SEND_SHAPE } from '../../validation/schemas/delivery-schemas.mjs';
import { currentVersion } from '../../domain/templates/template.mjs';
import { translationIn } from '../../domain/templates/template-version.mjs';
import { chooseLocale, requestedSendLocale } from '../../domain/sending/locale-choice.mjs';
import { createNotification } from '../../domain/sending/notification.mjs';
import { renderTranslation } from '../../rendering/message-renderer.mjs';
import { success } from '../../format/envelopes.mjs';
import { toNotificationView } from '../../format/notification-views.mjs';
import { persistOrg } from '../service-context.mjs';
import { templateOrNotFound } from '../lookups.mjs';
import { buildDeliveries } from './delivery-builder.mjs';

/**
 * `notifications.send` (§7.8): renders the current version of a template
 * in the chosen language, creates the deliveries and records the
 * notification with the next `seq`.
 *
 * Controls: INVALID_ARGUMENT, ALREADY_EXISTS (no idempotency), NOT_FOUND,
 * FAILED_PRECONDITION (archived), FAILED_PRECONDITION (rendering).
 *
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function sendNotification(context, rawArgs, request) {
  const args = requireShape(rawArgs, SEND_SHAPE);
  const state = context.repository.load(args.org);
  if (state.notifications.has(args.notification_id)) throw alreadyExists(args.notification_id);
  const template = templateOrNotFound(state, args.template_id);
  if (template.archived) throw failedPrecondition('template archived');
  const version = currentVersion(template);
  const preferences = state.preferencesOf(args.recipient);
  const choice = chooseLocale(version, requestedSendLocale(args.locale, preferences.locale));
  const message = renderTranslation(translationIn(version, choice.locale), args.vars);
  const deliveries = buildDeliveries({ category: template.category, preferences, message, at: request.at });
  const notification = createNotification({
    notification_id: args.notification_id,
    seq: state.nextSeq(),
    recipient: args.recipient,
    template_id: template.template_id,
    template_version: version.version,
    category: template.category,
    locale: choice.locale,
    fallback: choice.fallback,
    created_at: request.at,
    subject: message.subject,
    body: message.body,
  }, deliveries);
  state.notifications.set(notification.notification_id, notification);
  persistOrg(context, args.org, state);
  return success(toNotificationView(notification));
}
