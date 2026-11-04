/**
 * In-memory store of the support module, partitioned by organisation.
 *
 * An organisation exists implicitly: reads of an unknown organisation see a
 * transient empty state, and an organisation is recorded only when a write
 * commits. Handlers therefore check everything first, mutate, then
 * {@link SupportStore#commit}.
 */

import { cloneJsonValue } from '../shared/json-copy.mjs';
import { sortByTextKey } from '../shared/ordering.mjs';
import { createEmptyOrgState } from './org-state.mjs';

/** Version tag of the persisted layout. */
export const SUPPORT_STATE_VERSION = 1;

/** Organisation-partitioned state. */
export class SupportStore {
  /**
   * @param {unknown} initialState persisted snapshot, or undefined
   */
  constructor(initialState) {
    /** @type {Record<string, OrgState>} */
    this.orgs = restoreOrgs(initialState);
  }

  /**
   * True when the organisation has been written at least once.
   * @param {string} org
   * @returns {boolean}
   */
  hasOrg(org) {
    return Object.prototype.hasOwnProperty.call(this.orgs, org);
  }

  /**
   * The state of an organisation; a fresh, unrecorded default for an unknown
   * one (mutating it has no effect until {@link SupportStore#commit}).
   * @param {string} org
   * @returns {OrgState}
   */
  org(org) {
    return this.hasOrg(org) ? this.orgs[org] : createEmptyOrgState();
  }

  /**
   * Records the organisation state after a successful write.
   * @param {string} org
   * @param {OrgState} orgState
   */
  commit(org, orgState) {
    this.orgs[org] = orgState;
  }

  /**
   * Identifiers of the recorded organisations, by code points.
   * @returns {string[]}
   */
  orgIds() {
    return sortByTextKey(Object.keys(this.orgs), (org) => org);
  }

  /**
   * JSON-serialisable copy of the whole state.
   * @returns {{ version: number, orgs: object }}
   */
  snapshot() {
    return { version: SUPPORT_STATE_VERSION, orgs: cloneJsonValue(this.orgs) };
  }
}

/**
 * Rebuilds the organisation table from a persisted snapshot.
 * @param {unknown} initialState
 * @returns {Record<string, object>}
 */
function restoreOrgs(initialState) {
  if (initialState === undefined || initialState === null || typeof initialState.orgs !== 'object') {
    return {};
  }
  return cloneJsonValue(initialState.orgs);
}
