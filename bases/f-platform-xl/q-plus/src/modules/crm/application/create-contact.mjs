/**
 * `crm.create_contact` (doc §5.3), with the automatic company attachment.
 */
import { CRM_ERROR_CODES, ensureCrm, ensureValidArgument } from '../shared/errors.mjs';
import { successResponse } from '../shared/responses.mjs';
import { contactView, hasContactMeans, newContactRecord } from '../domain/contact-record.mjs';
import { parseArgs } from '../validation/arg-schema.mjs';
import { domainOfEmail, emailArgValue, phoneArgValue } from '../validation/coordinates.mjs';
import { CREATE_CONTACT_SCHEMA } from '../validation/contact-schemas.mjs';

/**
 * Step 1 of `crm.create_contact`: shape, e-mail, phone (with `country`), tags (checked by the
 * schema), and at least one coordinate.
 * @param {unknown} rawArgs
 * @returns {Record<string, any>} parsed arguments with normalised `email` and `phone`
 */
export function parseNewContact(rawArgs) {
  const args = parseArgs(rawArgs, CREATE_CONTACT_SCHEMA);
  const email = emailArgValue(args.email);
  const phone = phoneArgValue(args.phone, args.country);
  ensureValidArgument(hasContactMeans({ email, phone }));
  return { ...args, email, phone };
}

/**
 * The company a new contact belongs to: the given one, or else the company whose domain is
 * exactly the domain of the contact's e-mail (if any).
 * @param {OrgState} org
 * @param {string | null} givenCompanyId
 * @param {string | null} email
 * @returns {string | null}
 */
export function resolveContactCompany(org, givenCompanyId, email) {
  if (givenCompanyId !== null) {
    return givenCompanyId;
  }
  if (email === null) {
    return null;
  }
  const company = org.companyWithDomain(domainOfEmail(email));
  return company === undefined ? null : company.company_id;
}

/**
 * `crm.create_contact`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @param {string} at
 * @returns {object}
 */
export function executeCreateContact(store, rawArgs, at) {
  const args = parseNewContact(rawArgs);
  const org = store.readOrg(args.org);
  ensureCrm(org.findContact(args.contact_id) === undefined, CRM_ERROR_CODES.ALREADY_EXISTS);
  const companyKnown = args.company_id === null || org.findCompany(args.company_id) !== undefined;
  ensureCrm(companyKnown, CRM_ERROR_CODES.NOT_FOUND);
  const contact = newContactRecord({
    contactId: args.contact_id,
    firstName: args.first_name,
    lastName: args.last_name,
    email: args.email,
    phone: args.phone,
    country: args.country,
    companyId: resolveContactCompany(org, args.company_id, args.email),
    tags: args.tags,
  }, at);
  org.addContact(contact);
  store.attachOrg(args.org, org);
  return successResponse({ contact: contactView(contact) });
}
