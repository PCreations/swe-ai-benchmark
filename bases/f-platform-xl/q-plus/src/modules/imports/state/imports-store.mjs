import { decodeImportsState, encodeImportsState } from './imports-codec.mjs';
import { OrganizationImports } from './organization-imports.mjs';

/**
 * Holder of the imports state, one {@link OrganizationImports} per
 * organisation. Reading an unknown organisation never creates it.
 */
export class ImportsStore {
  /**
   * @param {object | undefined} initialState
   * @param {() => void} onWrite
   */
  constructor(initialState, onWrite) {
    this.organizations = decodeImportsState(initialState);
    this.onWrite = onWrite;
  }

  /**
   * Space of `org` for reading (detached and empty when unknown).
   * @param {string} org
   * @returns {OrganizationImports}
   */
  read(org) {
    return this.organizations.get(org) ?? new OrganizationImports();
  }

  /**
   * Space of `org` for writing (created when unknown).
   * @param {string} org
   * @returns {OrganizationImports}
   */
  write(org) {
    let space = this.organizations.get(org);
    if (space === undefined) {
      space = new OrganizationImports();
      this.organizations.set(org, space);
    }
    return space;
  }

  /** Signals a committed write. */
  committed() {
    this.onWrite();
  }

  /**
   * JSON snapshot of the state.
   * @returns {object}
   */
  snapshot() {
    return encodeImportsState(this.organizations);
  }
}
