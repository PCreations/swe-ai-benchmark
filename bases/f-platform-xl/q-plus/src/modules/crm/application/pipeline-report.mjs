/**
 * `crm.pipeline_summary` (doc §5.14).
 */
import { CRM_ERROR_CODES, ensureCrm } from '../shared/errors.mjs';
import { successResponse } from '../shared/responses.mjs';
import { summarizePipeline } from '../domain/pipeline-summary.mjs';
import { hasArg, parseArgs } from '../validation/arg-schema.mjs';
import { PIPELINE_SUMMARY_SCHEMA } from '../validation/deal-schemas.mjs';

/** Steps 2 and 3: the filters must designate existing records (a merged contact exists). */
function checkSummaryFilters(org, args) {
  const companyKnown = !hasArg(args, 'company_id') || org.findCompany(args.company_id) !== undefined;
  ensureCrm(companyKnown, CRM_ERROR_CODES.NOT_FOUND);
  const contactKnown = !hasArg(args, 'contact_id') || org.findContact(args.contact_id) !== undefined;
  ensureCrm(contactKnown, CRM_ERROR_CODES.NOT_FOUND);
}

/**
 * The deals in scope: the deal's own `company_id` and `contact_id` must equal the provided
 * filters.
 * @param {OrgState} org
 * @param {Record<string, any>} args
 * @returns {DealRecord[]}
 */
export function dealsInScope(org, args) {
  return org.listDeals().filter((deal) =>
    (!hasArg(args, 'company_id') || deal.company_id === args.company_id)
    && (!hasArg(args, 'contact_id') || deal.contact_id === args.contact_id));
}

/**
 * `crm.pipeline_summary`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @param {string} at
 * @returns {object}
 */
export function executePipelineSummary(store, rawArgs, at) {
  const args = parseArgs(rawArgs, PIPELINE_SUMMARY_SCHEMA);
  const org = store.readOrg(args.org);
  checkSummaryFilters(org, args);
  return successResponse(summarizePipeline(dealsInScope(org, args), at));
}
