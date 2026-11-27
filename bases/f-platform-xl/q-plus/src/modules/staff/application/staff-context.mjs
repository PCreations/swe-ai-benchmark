/**
 * Per-request context of the staff services: store, request instant and
 * persistence hook.
 */

import { invalidArgument } from '../shared/staff-errors.mjs';
import { isUtcInstant } from '../time/request-instant.mjs';

/** Context of one operation. */
export class StaffContext {
  /**
   * @param {StaffStore} store
   * @param {() => void} markDirty
   * @param {{ at?: string } | undefined} request
   */
  constructor(store, markDirty, request) {
    if (!isUtcInstant(request?.at)) {
      invalidArgument('request.at is not an instant');
    }
    this.store = store;
    this.markDirty = markDirty;
    /** Request instant, the only clock; used for timestamps only. */
    this.at = request.at;
  }

  /**
   * State of an organisation (transient default when unknown).
   * @param {string} org
   * @returns {StaffOrg}
   */
  org(org) {
    return this.store.read(org);
  }

  /**
   * Records a successful write and asks the application to persist.
   * @param {string} org
   * @param {StaffOrg} orgState
   */
  persist(org, orgState) {
    this.store.save(org, orgState);
    this.markDirty();
  }
}
