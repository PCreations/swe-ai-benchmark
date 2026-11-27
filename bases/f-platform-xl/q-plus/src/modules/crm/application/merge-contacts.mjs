/**
 * `crm.merge_contacts` (doc §5.10): the secondary contact is absorbed into the primary one.
 */
import { CRM_ERROR_CODES, ensureCrm, ensureValidArgument } from '../shared/errors.mjs';
import { successResponse } from '../shared/responses.mjs';
import { MERGE_ACTIVITY_KIND, mergeActivitySubject, newActivityRecord } from '../domain/activity-record.mjs';
import { contactView, isMergedContact, markContactMerged } from '../domain/contact-record.mjs';
import { mergedPrimaryFields } from '../domain/merge-policy.mjs';
import { parseArgs } from '../validation/arg-schema.mjs';
import { MERGE_CONTACTS_SCHEMA } from '../validation/contact-schemas.mjs';
import { requireContact } from './contact-queries.mjs';

/**
 * Checks steps 1 to 4 and returns both contacts.
 * @param {OrgState} org
 * @param {Record<string, any>} args
 * @returns {{ primary: object, secondary: object }}
 */
function checkMerge(org, args) {
  const primary = requireContact(org, args.primary_id);
  const secondary = requireContact(org, args.secondary_id);
  ensureCrm(!isMergedContact(primary) && !isMergedContact(secondary), CRM_ERROR_CODES.FAILED_PRECONDITION);
  return { primary, secondary };
}

/**
 * Effects 2 and 3: re-assigns the deals and activities of the secondary to the primary.
 * @param {OrgState} org
 * @param {string} secondaryId
 * @param {string} primaryId
 * @returns {{ movedDeals: number, movedActivities: number }}
 */
export function reassignContactRecords(org, secondaryId, primaryId) {
  const deals = org.dealsOfContact(secondaryId);
  const activities = org.activitiesOfContact(secondaryId);
  for (const record of [...deals, ...activities]) {
    record.contact_id = primaryId;
  }
  return { movedDeals: deals.length, movedActivities: activities.length };
}

/**
 * Effect 5: records the merge activity on the primary (it consumes a sequence number).
 * @param {OrgState} org
 * @param {string} primaryId
 * @param {string} secondaryId
 * @param {string} at
 */
export function recordMergeActivity(org, primaryId, secondaryId, at) {
  org.addActivity(newActivityRecord({
    seq: org.allocateActivitySeq(),
    contactId: primaryId,
    dealId: null,
    kind: MERGE_ACTIVITY_KIND,
    subject: mergeActivitySubject(secondaryId),
    occurredAt: at,
  }, at));
}

/**
 * `crm.merge_contacts`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @param {string} at
 * @returns {object}
 */
export function executeMergeContacts(store, rawArgs, at) {
  const args = parseArgs(rawArgs, MERGE_CONTACTS_SCHEMA);
  ensureValidArgument(args.primary_id !== args.secondary_id);
  const org = store.readOrg(args.org);
  const { primary, secondary } = checkMerge(org, args);
  Object.assign(primary, mergedPrimaryFields(primary, secondary, args.prefer, at));
  const { movedDeals, movedActivities } = reassignContactRecords(org, secondary.contact_id, primary.contact_id);
  markContactMerged(secondary, primary.contact_id, at);
  recordMergeActivity(org, primary.contact_id, secondary.contact_id, at);
  return successResponse({
    contact: contactView(primary),
    moved_deals: movedDeals,
    moved_activities: movedActivities,
  });
}
