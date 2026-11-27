/**
 * Read-only API for other modules (§9). Never mutates and bypasses the
 * protocol; the caller passes the computation instant.
 */

import { renderReportRow } from '../format/ticket-summaries.mjs';
import { SlaEvaluator } from '../sla/sla-evaluator.mjs';
import { ticketsInIdOrder } from '../state/org-state.mjs';
import { parseInstant } from '../time/instants.mjs';

/**
 * Converts the `at` argument of an API call into epoch seconds.
 * @param {string | number} at instant text (or epoch seconds)
 * @returns {number}
 */
export function apiInstant(at) {
  if (typeof at === 'number') {
    return at;
  }
  const seconds = parseInstant(at);
  if (seconds === null) {
    throw new TypeError(`support api: invalid instant ${String(at)}`);
  }
  return seconds;
}

/**
 * Builds the `api` object of the module.
 * @param {SupportStore} store
 * @returns {{ orgs: () => string[], tickets: (org: string, at: string) => object[] }}
 */
export function createSupportApi(store) {
  return Object.freeze({
    orgs: () => store.orgIds(),
    tickets: (org, at) => {
      if (!store.hasOrg(org)) {
        return [];
      }
      const now = apiInstant(at);
      const orgState = store.org(org);
      const evaluator = new SlaEvaluator(orgState);
      return ticketsInIdOrder(orgState).map((ticket) => renderReportRow(ticket, evaluator.evaluate(ticket, now)));
    },
  });
}
