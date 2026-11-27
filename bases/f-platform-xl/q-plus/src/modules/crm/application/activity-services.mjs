/**
 * Activity use cases: `crm.log_activity` (doc §5.15) and `crm.list_activities` (doc §5.16).
 */
import { CRM_ERROR_CODES, ensureCrm, ensureValidArgument } from '../shared/errors.mjs';
import { compareCodePoints } from '../shared/ordering.mjs';
import { successResponse } from '../shared/responses.mjs';
import { activityView, newActivityRecord } from '../domain/activity-record.mjs';
import { isMergedContact, recordContactActivity } from '../domain/contact-record.mjs';
import { compareActivitiesForListing } from '../domain/listing-orders.mjs';
import { paginateSorted } from '../pagination/paginate.mjs';
import { hasArg, parseArgs } from '../validation/arg-schema.mjs';
import { LIST_ACTIVITIES_SCHEMA, LOG_ACTIVITY_SCHEMA } from '../validation/activity-schemas.mjs';
import { requireContact } from './contact-queries.mjs';
import { requireDeal } from './deal-services.mjs';

/**
 * Steps 4 and 5 of `crm.log_activity`: the optional deal must exist and belong to the contact.
 * @param {OrgState} org
 * @param {string | undefined} dealId
 * @param {string} contactId
 * @returns {string | null} the linked deal id
 */
export function checkActivityDeal(org, dealId, contactId) {
  if (dealId === undefined) {
    return null;
  }
  const deal = requireDeal(org, dealId);
  ensureCrm(deal.contact_id === contactId, CRM_ERROR_CODES.CONFLICT);
  return deal.deal_id;
}

/**
 * `crm.log_activity`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @param {string} at
 * @returns {object}
 */
export function executeLogActivity(store, rawArgs, at) {
  const args = parseArgs(rawArgs, LOG_ACTIVITY_SCHEMA);
  const org = store.readOrg(args.org);
  const contact = requireContact(org, args.contact_id);
  ensureCrm(!isMergedContact(contact), CRM_ERROR_CODES.FAILED_PRECONDITION);
  const dealId = checkActivityDeal(org, args.deal_id, contact.contact_id);
  const occurredAt = args.occurred_at ?? at;
  ensureCrm(compareCodePoints(occurredAt, at) <= 0, CRM_ERROR_CODES.OUT_OF_RANGE);
  const activity = newActivityRecord({
    seq: org.allocateActivitySeq(),
    contactId: contact.contact_id,
    dealId,
    kind: args.kind,
    subject: args.subject,
    occurredAt,
  }, at);
  org.addActivity(activity);
  recordContactActivity(contact, occurredAt);
  return successResponse({ activity: activityView(activity) });
}

/**
 * The activities of a contact, filtered by the optional `kind` and `deal_id`, in listing order.
 * @param {OrgState} org
 * @param {Record<string, any>} args
 * @returns {ActivityRecord[]}
 */
export function listedActivities(org, args) {
  return org.activitiesOfContact(args.contact_id)
    .filter((activity) => !hasArg(args, 'kind') || activity.kind === args.kind)
    .filter((activity) => !hasArg(args, 'deal_id') || activity.deal_id === args.deal_id)
    .sort(compareActivitiesForListing);
}

/**
 * `crm.list_activities`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @returns {object}
 */
export function executeListActivities(store, rawArgs) {
  const args = parseArgs(rawArgs, LIST_ACTIVITIES_SCHEMA);
  const org = store.readOrg(args.org);
  requireContact(org, args.contact_id);
  const cursorItem = hasArg(args, 'cursor') ? org.findActivity(args.cursor) : undefined;
  ensureValidArgument(!hasArg(args, 'cursor') || cursorItem !== undefined);
  const { page, nextCursor, total } = paginateSorted({
    items: listedActivities(org, args),
    compare: compareActivitiesForListing,
    cursorItem,
    limit: args.limit,
    cursorOf: (activity) => activity.activity_id,
  });
  return successResponse({ items: page.map(activityView), next_cursor: nextCursor, total });
}
