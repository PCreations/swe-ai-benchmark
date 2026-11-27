/**
 * Mapping of parsed arguments to event inputs (§6.1, §6.2): the organisation is separated from the
 * event fields, and only the documented event fields are kept.
 */

/** Fields of an event input. */
export const EVENT_INPUT_FIELDS = Object.freeze([
  'actor', 'action', 'severity', 'target_type', 'target_id', 'event_id', 'data',
]);

/**
 * Event input of parsed fields (absent optional fields stay absent).
 * @param {Record<string, any>} parsed
 * @returns {EventInput}
 */
export function toEventInput(parsed) {
  const input = {};
  for (const field of EVENT_INPUT_FIELDS) {
    if (parsed[field] !== undefined) {
      input[field] = parsed[field];
    }
  }
  return input;
}

/**
 * Organisation and event input of parsed `append` arguments.
 * @param {Record<string, any>} parsed
 * @returns {{org: string, input: EventInput}}
 */
export function splitAppendRequest(parsed) {
  return { org: parsed.org, input: toEventInput(parsed) };
}

/**
 * Organisation and event inputs of parsed `append_batch` arguments.
 * @param {{org: string, events: Array<Record<string, any>>}} parsed
 * @returns {{org: string, inputs: EventInput[]}}
 */
export function splitBatchRequest(parsed) {
  return { org: parsed.org, inputs: parsed.events.map((item) => toEventInput(item)) };
}

/**
 * Whether an input carries an idempotency key.
 * @param {EventInput} input
 * @returns {boolean}
 */
export function hasIdempotencyKey(input) {
  return input.event_id !== undefined;
}
