/**
 * Deal use cases: `crm.create_deal` (doc §5.11) and `crm.get_deal` (doc §5.13).
 */
import { CRM_ERROR_CODES, ensureCrm } from '../shared/errors.mjs';
import { dateOfInstant } from '../shared/calendar.mjs';
import { compareCodePoints } from '../shared/ordering.mjs';
import { successResponse } from '../shared/responses.mjs';
import { isMergedContact } from '../domain/contact-record.mjs';
import { dealView, newDealRecord } from '../domain/deal-record.mjs';
import { parseArgs } from '../validation/arg-schema.mjs';
import { CREATE_DEAL_SCHEMA, GET_DEAL_SCHEMA } from '../validation/deal-schemas.mjs';
import { requireContact } from './contact-queries.mjs';

/**
 * Looks up a deal or throws NOT_FOUND.
 * @param {OrgState} org
 * @param {string} dealId
 * @returns {DealRecord}
 */
export function requireDeal(org, dealId) {
  const deal = org.findDeal(dealId);
  ensureCrm(deal !== undefined, CRM_ERROR_CODES.NOT_FOUND);
  return deal;
}

/** Tells whether an expected close date lies before the date of `at` (the same day is fine). */
export function closesInThePast(expectedClose, at) {
  return expectedClose !== null && compareCodePoints(expectedClose, dateOfInstant(at)) < 0;
}

/**
 * `crm.create_deal`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @param {string} at
 * @returns {object}
 */
export function executeCreateDeal(store, rawArgs, at) {
  const args = parseArgs(rawArgs, CREATE_DEAL_SCHEMA);
  const org = store.readOrg(args.org);
  ensureCrm(org.findDeal(args.deal_id) === undefined, CRM_ERROR_CODES.ALREADY_EXISTS);
  const contact = requireContact(org, args.contact_id);
  ensureCrm(!isMergedContact(contact), CRM_ERROR_CODES.FAILED_PRECONDITION);
  ensureCrm(!closesInThePast(args.expected_close, at), CRM_ERROR_CODES.OUT_OF_RANGE);
  const deal = newDealRecord({
    dealId: args.deal_id,
    contactId: contact.contact_id,
    companyId: contact.company_id,
    title: args.title,
    amountCents: args.amount_cents,
    stage: args.stage,
    expectedClose: args.expected_close,
  }, at);
  org.addDeal(deal);
  return successResponse({ deal: dealView(deal) });
}

/**
 * `crm.get_deal`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @returns {object}
 */
export function executeGetDeal(store, rawArgs) {
  const args = parseArgs(rawArgs, GET_DEAL_SCHEMA);
  const deal = requireDeal(store.readOrg(args.org), args.deal_id);
  return successResponse({ deal: dealView(deal) });
}
