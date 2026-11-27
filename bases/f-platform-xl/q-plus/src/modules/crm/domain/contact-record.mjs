/**
 * Contact records (doc §3.2) and their invariants.
 */
import { compareCodePoints } from '../shared/ordering.mjs';

/** Contact statuses. */
export const CONTACT_STATUSES = Object.freeze({ ACTIVE: 'active', MERGED: 'merged' });

/**
 * @typedef {object} ContactRecord
 * @property {string} contact_id
 * @property {string} first_name
 * @property {string} last_name
 * @property {string | null} email normalised address
 * @property {string | null} phone E.164
 * @property {string} country
 * @property {string | null} company_id
 * @property {string[]} tags normalised, unique, sorted
 * @property {'active' | 'merged'} status
 * @property {string | null} merged_into
 * @property {string} created_at
 * @property {string} updated_at
 * @property {string | null} last_activity_at
 */

/**
 * Creates an active contact.
 * @param {object} fields normalised values of `crm.create_contact`
 * @param {string} at
 * @returns {ContactRecord}
 */
export function newContactRecord(fields, at) {
  return {
    contact_id: fields.contactId,
    first_name: fields.firstName,
    last_name: fields.lastName,
    email: fields.email,
    phone: fields.phone,
    country: fields.country,
    company_id: fields.companyId,
    tags: [...fields.tags],
    status: CONTACT_STATUSES.ACTIVE,
    merged_into: null,
    created_at: at,
    updated_at: at,
    last_activity_at: null,
  };
}

/** The `contact` view returned by the operations. */
export function contactView(contact) {
  return { ...contact, tags: [...contact.tags] };
}

/**
 * @param {ContactRecord} contact
 * @returns {boolean} whether the contact was absorbed by a merge (and is thus frozen)
 */
export function isMergedContact(contact) {
  return contact.status === CONTACT_STATUSES.MERGED;
}

/**
 * @param {ContactRecord} contact
 * @returns {boolean} whether the contact is active
 */
export function isActiveContact(contact) {
  return contact.status === CONTACT_STATUSES.ACTIVE;
}

/**
 * Invariant of an active contact: at least one way to reach it.
 * @param {{ email: string | null, phone: string | null }} coordinates
 * @returns {boolean}
 */
export function hasContactMeans(coordinates) {
  return coordinates.email !== null || coordinates.phone !== null;
}

/**
 * Freezes a contact absorbed by a merge (doc §5.10, effect 4).
 * @param {ContactRecord} contact mutated in place
 * @param {string} primaryId
 * @param {string} at
 */
export function markContactMerged(contact, primaryId, at) {
  contact.status = CONTACT_STATUSES.MERGED;
  contact.merged_into = primaryId;
  contact.updated_at = at;
}

/**
 * Moves `last_activity_at` forward when an activity is more recent (doc §5.15); `updated_at` is
 * deliberately left untouched.
 * @param {ContactRecord} contact mutated in place
 * @param {string} occurredAt
 */
export function recordContactActivity(contact, occurredAt) {
  const previous = contact.last_activity_at;
  if (previous === null || compareCodePoints(previous, occurredAt) < 0) {
    contact.last_activity_at = occurredAt;
  }
}
