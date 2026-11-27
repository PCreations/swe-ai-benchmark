/**
 * All organisations of the module and the snapshot format.
 *
 * An organisation exists as soon as an operation writes into it (doc §1). Reading an unknown
 * organisation yields a fresh, detached, empty {@link OrgState}; a write service attaches it
 * with {@link CrmStore#attachOrg} once its checks have passed, so a failed write never creates
 * an organisation.
 */
import { compareCodePoints } from '../shared/ordering.mjs';
import { OrgState } from './org-state.mjs';
import { decodeOrg, encodeOrg } from './org-codec.mjs';

/** Version tag of the snapshot layout. */
export const CRM_SNAPSHOT_FORMAT = 'crm/1';

/**
 * Registry of organisations.
 */
export class CrmStore {
  constructor() {
    /** @type {Map<string, OrgState>} */
    this.orgs = new Map();
  }

  /**
   * Rebuilds a store from a snapshot (`undefined` on first start).
   * @param {unknown} snapshot
   * @returns {CrmStore}
   */
  static fromSnapshot(snapshot) {
    const store = new CrmStore();
    const encodedOrgs = snapshot && Array.isArray(snapshot.orgs) ? snapshot.orgs : [];
    for (const encoded of encodedOrgs) {
      store.orgs.set(encoded.org, decodeOrg(encoded));
    }
    return store;
  }

  /**
   * The state of an organisation; an unknown one reads as empty and stays detached.
   * @param {string} orgId
   * @returns {OrgState}
   */
  readOrg(orgId) {
    return this.orgs.get(orgId) ?? new OrgState();
  }

  /**
   * Registers an organisation after a successful write (no-op when already registered).
   * @param {string} orgId
   * @param {OrgState} state
   */
  attachOrg(orgId, state) {
    if (!this.orgs.has(orgId)) {
      this.orgs.set(orgId, state);
    }
  }

  /**
   * A JSON-serialisable copy of the whole state, organisations sorted by identifier.
   * @returns {{ format: string, orgs: object[] }}
   */
  toSnapshot() {
    const orgIds = [...this.orgs.keys()].sort(compareCodePoints);
    return {
      format: CRM_SNAPSHOT_FORMAT,
      orgs: orgIds.map((orgId) => encodeOrg(orgId, this.orgs.get(orgId))),
    };
  }
}
