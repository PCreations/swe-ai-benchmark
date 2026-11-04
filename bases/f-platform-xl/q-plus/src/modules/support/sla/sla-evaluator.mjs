/**
 * Full SLA evaluation of a ticket, always recomputed from the current state
 * (calendar, holidays, policy of the current priority, ticket history).
 */

import { calendarOfOrg } from '../state/org-state.mjs';
import { evaluateFirstResponse } from './first-response-sla.mjs';
import { evaluateResolution } from './resolution-sla.mjs';
import { policyForPriority } from './sla-policies.mjs';
import { BREACHED } from './sla-states.mjs';

/**
 * @typedef {object} TicketSla
 * @property {FirstResponseSla} firstResponse
 * @property {ResolutionSla} resolution
 * @property {boolean} breached true when either state is "breached"
 */

/** Evaluates tickets of one organisation, sharing its calendar. */
export class SlaEvaluator {
  /**
   * @param {OrgState} orgState
   */
  constructor(orgState) {
    this.orgState = orgState;
    this.calendar = calendarOfOrg(orgState);
  }

  /**
   * @param {TicketRecord} ticket
   * @param {number} now
   * @returns {TicketSla}
   */
  evaluate(ticket, now) {
    const policy = policyForPriority(this.orgState.policies, ticket.priority);
    const firstResponse = evaluateFirstResponse(ticket, this.calendar, policy, now);
    const resolution = evaluateResolution(ticket, this.calendar, policy, now);
    return { firstResponse, resolution, breached: isBreachedSla(firstResponse, resolution) };
  }
}

/**
 * A ticket is in breach when at least one of its two states is "breached".
 * @param {{ state: string }} firstResponse
 * @param {{ state: string }} resolution
 * @returns {boolean}
 */
export function isBreachedSla(firstResponse, resolution) {
  return firstResponse.state === BREACHED || resolution.state === BREACHED;
}
