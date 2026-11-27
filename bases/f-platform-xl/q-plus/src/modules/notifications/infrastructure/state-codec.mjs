import { OrgNotifications } from '../domain/org-notifications.mjs';
import { copyJson } from '../shared/json-copy.mjs';
import { encodeTemplate, decodeTemplate } from './template-codec.mjs';

/**
 * Snapshot of the module (§9): every organisation with its templates and
 * versions, preferences, notifications and deliveries, digests and
 * counters. Collections are arrays, never objects keyed by identifiers.
 */

/** Version of the snapshot format. */
export const NOTIFICATIONS_SNAPSHOT_FORMAT = 1;

/**
 * @param {Iterable<[string, OrgNotifications]>} organisations
 * @returns {{ format: number, organisations: object[] }}
 */
export function encodeNotificationsState(organisations) {
  const encoded = [];
  for (const [org, state] of organisations) {
    encoded.push({
      org,
      templates: [...state.templates.values()].map(encodeTemplate),
      preferences: copyJson([...state.preferences.values()]),
      notifications: copyJson([...state.notifications.values()]),
      digests: copyJson([...state.digests.values()]),
      last_seq: state.lastSeq,
      last_digest_number: state.lastDigestNumber,
    });
  }
  return { format: NOTIFICATIONS_SNAPSHOT_FORMAT, organisations: encoded };
}

/**
 * @param {any} snapshot `undefined` on first start
 * @returns {Map<string, OrgNotifications>}
 */
export function decodeNotificationsState(snapshot) {
  const organisations = new Map();
  for (const encoded of snapshot?.organisations ?? []) {
    organisations.set(encoded.org, decodeOrgNotifications(encoded));
  }
  return organisations;
}

/**
 * @param {any} encoded
 * @returns {OrgNotifications}
 */
function decodeOrgNotifications(encoded) {
  const state = new OrgNotifications();
  for (const template of encoded.templates) state.templates.set(template.template_id, decodeTemplate(template));
  for (const preferences of encoded.preferences) state.preferences.set(preferences.recipient, copyJson(preferences));
  for (const notification of encoded.notifications) {
    state.notifications.set(notification.notification_id, copyJson(notification));
  }
  for (const digest of encoded.digests) state.digests.set(digest.digest_id, copyJson(digest));
  state.lastSeq = encoded.last_seq;
  state.lastDigestNumber = encoded.last_digest_number;
  return state;
}
