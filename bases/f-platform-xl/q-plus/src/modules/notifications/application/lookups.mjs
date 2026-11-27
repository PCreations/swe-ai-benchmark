import { notFound } from '../errors/notification-error.mjs';
import { currentVersion, versionNumbered } from '../domain/templates/template.mjs';

/**
 * Lookups failing with `NOT_FOUND`.
 */

/**
 * @param {OrgNotifications} state
 * @param {string} templateId
 */
export function templateOrNotFound(state, templateId) {
  const template = state.templates.get(templateId);
  if (template === undefined) throw notFound(`template ${templateId}`);
  return template;
}

/**
 * Requested version, or the current one when `number` is omitted.
 * @param {Template} template
 * @param {number|undefined} number
 */
export function versionOrNotFound(template, number) {
  if (number === undefined) return currentVersion(template);
  const version = versionNumbered(template, number);
  if (version === undefined) throw notFound(`version ${number}`);
  return version;
}

/**
 * @param {OrgNotifications} state
 * @param {string} notificationId
 */
export function notificationOrNotFound(state, notificationId) {
  const notification = state.notifications.get(notificationId);
  if (notification === undefined) throw notFound(`notification ${notificationId}`);
  return notification;
}

/**
 * @param {OrgNotifications} state
 * @param {string} digestId
 */
export function digestOrNotFound(state, digestId) {
  const digest = state.digests.get(digestId);
  if (digest === undefined) throw notFound(`digest ${digestId}`);
  return digest;
}
