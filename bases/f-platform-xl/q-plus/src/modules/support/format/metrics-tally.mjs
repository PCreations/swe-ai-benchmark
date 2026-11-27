/**
 * Counters of `support.metrics` (§8.11).
 */

import { basisPointsOrNull, roundHalfUp } from '../shared/rounding.mjs';
import { FIRST_RESPONSE_STATES, RESOLUTION_STATES } from '../sla/sla-states.mjs';
import { PRIORITIES, STATUSES } from '../tickets/ticket-vocabulary.mjs';

/**
 * An object with every key set to zero.
 * @param {readonly string[]} keys
 * @returns {Record<string, number>}
 */
export function zeroCounters(keys) {
  return Object.fromEntries(keys.map((key) => [key, 0]));
}

/** Accumulates the indicators of a ticket population. */
export class MetricsTally {
  constructor() {
    this.created = 0;
    this.byStatus = zeroCounters(STATUSES);
    this.byPriority = zeroCounters(PRIORITIES);
    this.firstResponse = zeroCounters(FIRST_RESPONSE_STATES);
    this.resolution = zeroCounters(RESOLUTION_STATES);
    this.responseSeconds = 0;
    this.responseCount = 0;
    this.escalated = 0;
    this.reopened = 0;
  }

  /**
   * Adds one ticket.
   * @param {TicketRecord} ticket
   * @param {TicketSla} sla
   * @param {number | null} responseSeconds business seconds to first response
   */
  add(ticket, sla, responseSeconds) {
    this.created += 1;
    this.byStatus[ticket.status] += 1;
    this.byPriority[ticket.priority] += 1;
    this.firstResponse[sla.firstResponse.state] += 1;
    this.resolution[sla.resolution.state] += 1;
    if (responseSeconds !== null) {
      this.responseSeconds += responseSeconds;
      this.responseCount += 1;
    }
    this.escalated += ticket.escalation_level > 0 ? 1 : 0;
    this.reopened += ticket.reopen_count > 0 ? 1 : 0;
  }

  /**
   * Average first response in minutes, rounded half up, or null.
   * @returns {number | null}
   */
  averageResponseMinutes() {
    return this.responseCount === 0 ? null : roundHalfUp(this.responseSeconds, this.responseCount * 60);
  }

  /**
   * The response body (without `ok`, `from`, `to`).
   * @returns {object}
   */
  render() {
    return {
      created: this.created,
      by_status: { ...this.byStatus },
      by_priority: { ...this.byPriority },
      first_response: withCompliance(this.firstResponse),
      resolution: withCompliance(this.resolution),
      avg_first_response_minutes: this.averageResponseMinutes(),
      escalated: this.escalated,
      reopened: this.reopened,
    };
  }
}

/**
 * Copies state counters and appends `compliance_bp`.
 * @param {Record<string, number>} counters
 * @returns {Record<string, number | null>}
 */
export function withCompliance(counters) {
  return { ...counters, compliance_bp: basisPointsOrNull(counters.met, counters.met + counters.breached) };
}
