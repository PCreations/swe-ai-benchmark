/**
 * In-memory store of every organisation. Reads of an unknown organisation see a transient empty
 * organisation and leave the store untouched; writes create the organisation on first use.
 */
import { createOrganizationState } from './organization.mjs';
import { compareCodePoints } from './compare.mjs';

/** Holds the organisations of the ledger module, keyed by `org`. */
export class LedgerStore {
  /**
   * @param {Map<string, OrganizationState>} [organizations]
   */
  constructor(organizations = new Map()) {
    /** @type {Map<string, OrganizationState>} */
    this.organizations = organizations;
  }

  /**
   * Organisation for reading: the stored one, or a fresh empty one that is not stored.
   * @param {string} org
   * @returns {OrganizationState}
   */
  read(org) {
    return this.organizations.get(org) ?? createOrganizationState();
  }

  /**
   * Organisation for writing: created and stored on first use.
   * @param {string} org
   * @returns {OrganizationState}
   */
  write(org) {
    let organization = this.organizations.get(org);
    if (organization === undefined) {
      organization = createOrganizationState();
      this.organizations.set(org, organization);
    }
    return organization;
  }

  /**
   * Known organisation identifiers, sorted.
   * @returns {string[]}
   */
  organizationIds() {
    return [...this.organizations.keys()].sort(compareCodePoints);
  }
}
