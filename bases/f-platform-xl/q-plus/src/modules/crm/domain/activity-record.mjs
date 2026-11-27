/**
 * Activity records (doc §3.4).
 *
 * The record keeps its sequence number `seq` next to the generated `activity_id`, so that the
 * listing order compares numbers and not padded strings.
 */

/** Kinds a caller may log. */
export const LOGGABLE_ACTIVITY_KINDS = Object.freeze(['call', 'email', 'meeting', 'note']);

/** Kind reserved to the activity created by a merge. */
export const MERGE_ACTIVITY_KIND = 'merge';

/** Every kind, `merge` included (filter of `crm.list_activities`). */
export const ACTIVITY_KINDS = Object.freeze([...LOGGABLE_ACTIVITY_KINDS, MERGE_ACTIVITY_KIND]);

/** Prefix of generated identifiers. */
const ACTIVITY_ID_PREFIX = 'ACT-';

/** Minimum number of digits of the sequence number. */
const ACTIVITY_ID_DIGITS = 6;

/**
 * @typedef {object} ActivityRecord
 * @property {string} activity_id
 * @property {number} seq organisation sequence number
 * @property {string} contact_id
 * @property {string | null} deal_id
 * @property {string} kind
 * @property {string} subject
 * @property {string} occurred_at
 * @property {string} logged_at
 */

/** Formats an activity identifier: `ACT-` + the number zero-padded to at least 6 digits. */
export function formatActivityId(seq) {
  return ACTIVITY_ID_PREFIX + String(seq).padStart(ACTIVITY_ID_DIGITS, '0');
}

/**
 * Creates an activity record.
 * @param {{ seq: number, contactId: string, dealId: string | null, kind: string, subject: string,
 *   occurredAt: string }} fields
 * @param {string} at logging instant
 * @returns {ActivityRecord}
 */
export function newActivityRecord(fields, at) {
  return {
    activity_id: formatActivityId(fields.seq),
    seq: fields.seq,
    contact_id: fields.contactId,
    deal_id: fields.dealId,
    kind: fields.kind,
    subject: fields.subject,
    occurred_at: fields.occurredAt,
    logged_at: at,
  };
}

/** Subject of the activity recorded by a merge. */
export function mergeActivitySubject(secondaryId) {
  return `merged ${secondaryId}`;
}

/**
 * The `activity` view (without the internal sequence number).
 * @param {ActivityRecord} activity
 * @returns {object}
 */
export function activityView(activity) {
  const view = { ...activity };
  delete view.seq;
  return view;
}
