/**
 * Rendering of the `sla` block (§5.5).
 */

import { formatInstant, formatOptionalInstant } from '../time/instants.mjs';

/**
 * @param {TicketSla} sla
 * @returns {object}
 */
export function renderSlaBlock(sla) {
  return {
    first_response: {
      target_minutes: sla.firstResponse.target_minutes,
      due: formatInstant(sla.firstResponse.due),
      state: sla.firstResponse.state,
    },
    resolution: {
      target_minutes: sla.resolution.target_minutes,
      due: formatOptionalInstant(sla.resolution.due),
      state: sla.resolution.state,
      elapsed_minutes: sla.resolution.elapsed_minutes,
    },
  };
}
