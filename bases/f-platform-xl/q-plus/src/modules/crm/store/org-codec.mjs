/**
 * JSON encoding of an organisation (doc §7). Records are already plain JSON objects; the codec
 * only turns maps into arrays sorted by identifier (so that a snapshot never depends on the
 * insertion order) and back.
 */
import { compareCodePoints, comparingBy } from '../shared/ordering.mjs';
import { OrgState } from './org-state.mjs';

/**
 * @typedef {object} EncodedOrg
 * @property {string} org
 * @property {number} activity_seq
 * @property {object[]} companies
 * @property {object[]} contacts
 * @property {object[]} deals
 * @property {object[]} activities
 */

/** Copies the records of a map, sorted by key. */
function encodeRecords(records) {
  return [...records.entries()]
    .sort(comparingBy((entry) => entry[0], compareCodePoints))
    .map((entry) => structuredClone(entry[1]));
}

/** Fills a map from encoded records. */
function decodeRecords(target, records, idField) {
  for (const record of records ?? []) {
    target.set(record[idField], structuredClone(record));
  }
}

/**
 * Encodes one organisation.
 * @param {string} orgId
 * @param {OrgState} state
 * @returns {EncodedOrg}
 */
export function encodeOrg(orgId, state) {
  return {
    org: orgId,
    activity_seq: state.activitySeq,
    companies: encodeRecords(state.companies),
    contacts: encodeRecords(state.contacts),
    deals: encodeRecords(state.deals),
    activities: encodeRecords(state.activities),
  };
}

/**
 * Rebuilds one organisation.
 * @param {EncodedOrg} encoded
 * @returns {OrgState}
 */
export function decodeOrg(encoded) {
  const state = new OrgState();
  state.activitySeq = encoded.activity_seq ?? 0;
  decodeRecords(state.companies, encoded.companies, 'company_id');
  decodeRecords(state.contacts, encoded.contacts, 'contact_id');
  decodeRecords(state.deals, encoded.deals, 'deal_id');
  decodeRecords(state.activities, encoded.activities, 'activity_id');
  return state;
}
