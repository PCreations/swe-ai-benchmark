/**
 * In-memory store of the staff module, partitioned by organisation. An
 * unknown organisation reads as an empty one with default rules; it is
 * recorded only when a write commits.
 */

import { copyJson } from '../shared/deep-copy.mjs';
import { sortedByKey } from '../shared/text-order.mjs';
import { decodeStaffSnapshot } from './snapshot-codec.mjs';
import { createEmptyStaffOrg } from './staff-org.mjs';

/** Version tag of the persisted layout. */
export const STAFF_STATE_VERSION = 1;

/** Organisation-partitioned state. */
export class StaffStore {
  /**
   * @param {unknown} initialState persisted snapshot, or undefined
   */
  constructor(initialState) {
    /** @type {Record<string, StaffOrg>} */
    this.orgs = decodeStaffSnapshot(initialState);
  }

  /**
   * @param {string} org
   * @returns {boolean}
   */
  isKnown(org) {
    return Object.hasOwn(this.orgs, org);
  }

  /**
   * State of an organisation; a transient empty one when unknown.
   * @param {string} org
   * @returns {StaffOrg}
   */
  read(org) {
    return this.isKnown(org) ? this.orgs[org] : createEmptyStaffOrg();
  }

  /**
   * Records an organisation after a successful write.
   * @param {string} org
   * @param {StaffOrg} orgState
   */
  save(org, orgState) {
    this.orgs[org] = orgState;
  }

  /**
   * Recorded organisations, by code points.
   * @returns {string[]}
   */
  knownOrgs() {
    return sortedByKey(Object.keys(this.orgs), (org) => org);
  }

  /**
   * JSON-serialisable copy of the state.
   * @returns {{ version: number, orgs: object }}
   */
  snapshot() {
    return { version: STAFF_STATE_VERSION, orgs: copyJson(this.orgs) };
  }
}
