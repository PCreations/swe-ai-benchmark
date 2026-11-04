/**
 * Event view (§3.1 « vue événement »): exactly eleven fields in documented order, detached from
 * the stored record so that callers can never alter the chain.
 */

/**
 * Detached copy of a flat `data` payload.
 * @param {Record<string, null|boolean|number|string>} data
 * @returns {Record<string, null|boolean|number|string>}
 */
export function copyEventData(data) {
  return { ...data };
}

/**
 * Event view.
 * @param {AuditEvent} event
 * @returns {AuditEvent}
 */
export function toEventView(event) {
  return {
    seq: event.seq,
    at: event.at,
    actor: event.actor,
    action: event.action,
    severity: event.severity,
    target_type: event.target_type,
    target_id: event.target_id,
    event_id: event.event_id,
    data: copyEventData(event.data),
    prev_hash: event.prev_hash,
    hash: event.hash,
  };
}

/**
 * Views of a list of events, order preserved.
 * @param {AuditEvent[]} events
 * @returns {AuditEvent[]}
 */
export function toEventViews(events) {
  return events.map((event) => toEventView(event));
}
