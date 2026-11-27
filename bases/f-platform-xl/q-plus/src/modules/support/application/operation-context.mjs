/**
 * Per-request context handed to the application services: the store, the
 * request clock and the persistence hook.
 */

import { rejectArgument } from '../shared/errors.mjs';
import { parseInstant } from '../time/instants.mjs';
import { SlaEvaluator } from '../sla/sla-evaluator.mjs';

/** Context of one operation. */
export class OperationContext {
  /**
   * @param {SupportStore} store
   * @param {() => void} markDirty
   * @param {{ at?: string } | undefined} request
   */
  constructor(store, markDirty, request) {
    this.store = store;
    this.markDirty = markDirty;
    this.now = requestClock(request);
  }

  /**
   * State of an organisation (transient default when unknown).
   * @param {string} org
   * @returns {OrgState}
   */
  orgState(org) {
    return this.store.org(org);
  }

  /**
   * SLA evaluator bound to an organisation.
   * @param {OrgState} orgState
   * @returns {SlaEvaluator}
   */
  slaEvaluator(orgState) {
    return new SlaEvaluator(orgState);
  }

  /**
   * Records a successful write and asks the application to persist.
   * @param {string} org
   * @param {OrgState} orgState
   */
  commit(org, orgState) {
    this.store.commit(org, orgState);
    this.markDirty();
  }
}

/**
 * The request instant `at` in epoch seconds, the only clock of the module.
 * @param {{ at?: string } | undefined} request
 * @returns {number}
 */
export function requestClock(request) {
  const seconds = parseInstant(request?.at);
  if (seconds === null) {
    rejectArgument('request.at is not an instant');
  }
  return seconds;
}
