/**
 * Company use cases: `crm.create_company` (doc §5.1) and `crm.update_company` (doc §5.2).
 *
 * Every service follows the documented order of checks, throws a CrmError on the first failing
 * one, and only then mutates the organisation.
 */
import { CRM_ERROR_CODES, ensureCrm } from '../shared/errors.mjs';
import { successResponse } from '../shared/responses.mjs';
import { applyCompanyChanges, companyView, newCompanyRecord } from '../domain/company-record.mjs';
import { hasArg, parseArgs, requireAnyArg } from '../validation/arg-schema.mjs';
import { companyDomainArgValue } from '../validation/coordinates.mjs';
import { COMPANY_UPDATABLE_FIELDS, CREATE_COMPANY_SCHEMA, UPDATE_COMPANY_SCHEMA } from '../validation/company-schemas.mjs';

/**
 * Tells whether a domain is carried by a company other than `companyId`.
 * @param {OrgState} org
 * @param {string | null} domain
 * @param {string | null} companyId the company allowed to keep the domain
 * @returns {boolean}
 */
export function domainTakenByOther(org, domain, companyId) {
  if (domain === null) {
    return false;
  }
  const holder = org.companyWithDomain(domain);
  return holder !== undefined && holder.company_id !== companyId;
}

/**
 * `crm.create_company`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @param {string} at
 * @returns {object}
 */
export function executeCreateCompany(store, rawArgs, at) {
  const args = parseArgs(rawArgs, CREATE_COMPANY_SCHEMA);
  const domain = companyDomainArgValue(args.domain);
  const org = store.readOrg(args.org);
  ensureCrm(org.findCompany(args.company_id) === undefined, CRM_ERROR_CODES.ALREADY_EXISTS);
  ensureCrm(!domainTakenByOther(org, domain, null), CRM_ERROR_CODES.CONFLICT);
  const company = newCompanyRecord({ companyId: args.company_id, name: args.name, domain, at });
  org.addCompany(company);
  store.attachOrg(args.org, org);
  return successResponse({ company: companyView(company) });
}

/**
 * Parses and checks the shape of `crm.update_company` (step 1).
 * @param {unknown} rawArgs
 * @returns {{ args: Record<string, any>, changes: { name?: string, domain?: string | null } }}
 */
function parseCompanyUpdate(rawArgs) {
  const args = parseArgs(rawArgs, UPDATE_COMPANY_SCHEMA);
  requireAnyArg(args, COMPANY_UPDATABLE_FIELDS);
  const changes = {};
  if (hasArg(args, 'name')) {
    changes.name = args.name;
  }
  if (hasArg(args, 'domain')) {
    changes.domain = companyDomainArgValue(args.domain);
  }
  return { args, changes };
}

/**
 * `crm.update_company`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @param {string} at
 * @returns {object}
 */
export function executeUpdateCompany(store, rawArgs, at) {
  const { args, changes } = parseCompanyUpdate(rawArgs);
  const org = store.readOrg(args.org);
  const company = org.findCompany(args.company_id);
  ensureCrm(company !== undefined, CRM_ERROR_CODES.NOT_FOUND);
  const newDomain = changes.domain === undefined ? null : changes.domain;
  ensureCrm(!domainTakenByOther(org, newDomain, company.company_id), CRM_ERROR_CODES.CONFLICT);
  applyCompanyChanges(company, changes, at);
  return successResponse({ company: companyView(company) });
}
