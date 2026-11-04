/**
 * `crm.update_contact` (doc §5.4). The phone is validated late (step 4) because it depends on
 * the contact's recorded country.
 */
import { CRM_ERROR_CODES, ensureCrm } from '../shared/errors.mjs';
import { successResponse } from '../shared/responses.mjs';
import { contactView, hasContactMeans, isMergedContact } from '../domain/contact-record.mjs';
import { hasArg, parseArgs, requireAnyArg } from '../validation/arg-schema.mjs';
import { emailArgValue, phoneArgValue } from '../validation/coordinates.mjs';
import { CONTACT_UPDATABLE_FIELDS, UPDATE_CONTACT_SCHEMA } from '../validation/contact-schemas.mjs';

/** Fields copied unchanged from the arguments when present. */
const DIRECT_CONTACT_FIELDS = Object.freeze(['first_name', 'last_name', 'company_id', 'tags']);

/**
 * Step 1: shape, at least one optional field, valid e-mail, valid tags.
 * @param {unknown} rawArgs
 * @returns {Record<string, any>}
 */
export function parseContactUpdate(rawArgs) {
  const args = parseArgs(rawArgs, UPDATE_CONTACT_SCHEMA);
  requireAnyArg(args, CONTACT_UPDATABLE_FIELDS);
  if (hasArg(args, 'email')) {
    args.email = emailArgValue(args.email);
  }
  return args;
}

/**
 * Collects the changes to apply, phone included (step 4, with the effective country).
 * @param {Record<string, any>} args parsed arguments
 * @param {ContactRecord} contact
 * @returns {Record<string, any>} the new values of the provided fields
 */
export function contactChanges(args, contact) {
  const country = hasArg(args, 'country') ? args.country : contact.country;
  const changes = { country };
  for (const field of [...DIRECT_CONTACT_FIELDS, 'email']) {
    if (hasArg(args, field)) {
      changes[field] = args[field];
    }
  }
  if (hasArg(args, 'phone')) {
    changes.phone = phoneArgValue(args.phone, country);
  }
  return changes;
}

/**
 * Checks steps 2 to 6 and returns the contact with its pending changes.
 * @param {OrgState} org
 * @param {Record<string, any>} args
 * @returns {{ contact: object, changes: Record<string, any> }}
 */
function checkContactUpdate(org, args) {
  const contact = org.findContact(args.contact_id);
  ensureCrm(contact !== undefined, CRM_ERROR_CODES.NOT_FOUND);
  ensureCrm(!isMergedContact(contact), CRM_ERROR_CODES.FAILED_PRECONDITION);
  const changes = contactChanges(args, contact);
  const companyId = changes.company_id ?? null;
  ensureCrm(companyId === null || org.findCompany(companyId) !== undefined, CRM_ERROR_CODES.NOT_FOUND);
  ensureCrm(hasContactMeans({ ...contact, ...changes }), CRM_ERROR_CODES.FAILED_PRECONDITION);
  return { contact, changes };
}

/**
 * `crm.update_contact`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @param {string} at
 * @returns {object}
 */
export function executeUpdateContact(store, rawArgs, at) {
  const args = parseContactUpdate(rawArgs);
  const { contact, changes } = checkContactUpdate(store.readOrg(args.org), args);
  Object.assign(contact, changes, { updated_at: at });
  return successResponse({ contact: contactView(contact) });
}
