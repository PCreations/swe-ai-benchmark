/**
 * Legal holds (§6.10, §6.11): a hold freezes the events of a target type, optionally restricted
 * to one target id, and stops the purge at the first frozen event.
 */

/**
 * @typedef {object} LegalHold
 * @property {string} hold_id
 * @property {string} target_type
 * @property {string|null} target_id
 * @property {string} reason
 * @property {string} placed_at
 */

/**
 * Builds a hold.
 * @param {{hold_id: string, target_type: string, target_id?: string, reason: string}} input
 * @param {string} at
 * @returns {LegalHold}
 */
export function createLegalHold(input, at) {
  return {
    hold_id: input.hold_id,
    target_type: input.target_type,
    target_id: input.target_id ?? null,
    reason: input.reason,
    placed_at: at,
  };
}

/**
 * Whether a hold covers an event.
 * @param {LegalHold} hold
 * @param {{target_type: string, target_id: string}} event
 * @returns {boolean}
 */
export function holdCoversEvent(hold, event) {
  return hold.target_type === event.target_type
    && (hold.target_id === null || hold.target_id === event.target_id);
}

/**
 * Whether any hold covers an event.
 * @param {Iterable<LegalHold>} holds
 * @param {{target_type: string, target_id: string}} event
 * @returns {boolean}
 */
export function isEventFrozen(holds, event) {
  for (const hold of holds) {
    if (holdCoversEvent(hold, event)) {
      return true;
    }
  }
  return false;
}

/**
 * Hold view, fields in documented order.
 * @param {LegalHold} hold
 * @returns {LegalHold}
 */
export function toHoldView(hold) {
  return {
    hold_id: hold.hold_id,
    target_type: hold.target_type,
    target_id: hold.target_id,
    reason: hold.reason,
    placed_at: hold.placed_at,
  };
}
