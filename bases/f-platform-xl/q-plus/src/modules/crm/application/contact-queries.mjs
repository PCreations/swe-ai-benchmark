/**
 * Read-only contact use cases: `crm.get_contact` (doc §5.5) and `crm.normalize` (doc §5.6).
 */
import { CRM_ERROR_CODES, ensureCrm } from '../shared/errors.mjs';
import { compareCodePoints } from '../shared/ordering.mjs';
import { successResponse } from '../shared/responses.mjs';
import { contactView } from '../domain/contact-record.mjs';
import { normEmail } from '../normalization/email.mjs';
import { normPhone } from '../normalization/phone.mjs';
import { hasArg, parseArgs, requireAnyArg } from '../validation/arg-schema.mjs';
import { GET_CONTACT_SCHEMA } from '../validation/contact-schemas.mjs';
import { NORMALIZABLE_FIELDS, NORMALIZE_SCHEMA } from '../validation/discovery-schemas.mjs';

/**
 * Looks up a contact or throws NOT_FOUND.
 * @param {OrgState} org
 * @param {string} contactId
 * @returns {ContactRecord}
 */
export function requireContact(org, contactId) {
  const contact = org.findContact(contactId);
  ensureCrm(contact !== undefined, CRM_ERROR_CODES.NOT_FOUND);
  return contact;
}

/**
 * `crm.get_contact`: the contact, the ids of its deals (sorted) and its activity count.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @returns {object}
 */
export function executeGetContact(store, rawArgs) {
  const args = parseArgs(rawArgs, GET_CONTACT_SCHEMA);
  const org = store.readOrg(args.org);
  const contact = requireContact(org, args.contact_id);
  const dealIds = org.dealsOfContact(contact.contact_id).map((deal) => deal.deal_id).sort(compareCodePoints);
  return successResponse({
    contact: contactView(contact),
    deal_ids: dealIds,
    activity_count: org.activitiesOfContact(contact.contact_id).length,
  });
}

/**
 * `crm.normalize`: exposes the rules of §4 without any effect. Invalid coordinates are reported
 * in the response, not as errors.
 * @param {CrmStore} _store unused: the operation reads nothing
 * @param {unknown} rawArgs
 * @returns {object}
 */
export function executeNormalize(_store, rawArgs) {
  const args = parseArgs(rawArgs, NORMALIZE_SCHEMA);
  requireAnyArg(args, NORMALIZABLE_FIELDS);
  const fields = {};
  if (hasArg(args, 'email')) {
    fields.email = normEmail(args.email);
  }
  if (hasArg(args, 'phone')) {
    fields.phone = normPhone(args.phone, args.country);
  }
  return successResponse(fields);
}
