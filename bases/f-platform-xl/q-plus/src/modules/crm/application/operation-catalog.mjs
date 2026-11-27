/**
 * The sixteen documented operations, their service and whether they write.
 */
import { executeListActivities, executeLogActivity } from './activity-services.mjs';
import { executeCreateCompany, executeUpdateCompany } from './company-services.mjs';
import { executeGetContact, executeNormalize } from './contact-queries.mjs';
import { executeCreateContact } from './create-contact.mjs';
import { executeCreateDeal, executeGetDeal } from './deal-services.mjs';
import { executeFindDuplicates, executeScanDuplicates } from './duplicate-services.mjs';
import { executeMergeContacts } from './merge-contacts.mjs';
import { executeMoveDeal } from './move-deal.mjs';
import { executePipelineSummary } from './pipeline-report.mjs';
import { executeSearchContacts } from './search-contacts.mjs';
import { executeUpdateContact } from './update-contact.mjs';

/**
 * @typedef {(store: CrmStore, args: unknown, at: string) => object} CrmService
 * @typedef {{ name: string, execute: CrmService, writes: boolean }} CrmOperation
 */

/**
 * Declares an operation.
 * @param {string} name
 * @param {CrmService} execute
 * @param {boolean} writes whether a success modifies the state
 * @returns {CrmOperation}
 */
function crmOperation(name, execute, writes) {
  return Object.freeze({ name, execute, writes });
}

/** @type {readonly CrmOperation[]} */
export const CRM_OPERATIONS = Object.freeze([
  crmOperation('crm.create_company', executeCreateCompany, true),
  crmOperation('crm.update_company', executeUpdateCompany, true),
  crmOperation('crm.create_contact', executeCreateContact, true),
  crmOperation('crm.update_contact', executeUpdateContact, true),
  crmOperation('crm.get_contact', executeGetContact, false),
  crmOperation('crm.normalize', executeNormalize, false),
  crmOperation('crm.find_duplicates', executeFindDuplicates, false),
  crmOperation('crm.scan_duplicates', executeScanDuplicates, false),
  crmOperation('crm.merge_contacts', executeMergeContacts, true),
  crmOperation('crm.create_deal', executeCreateDeal, true),
  crmOperation('crm.move_deal', executeMoveDeal, true),
  crmOperation('crm.get_deal', executeGetDeal, false),
  crmOperation('crm.pipeline_summary', executePipelineSummary, false),
  crmOperation('crm.log_activity', executeLogActivity, true),
  crmOperation('crm.list_activities', executeListActivities, false),
  crmOperation('crm.search_contacts', executeSearchContacts, false),
]);
