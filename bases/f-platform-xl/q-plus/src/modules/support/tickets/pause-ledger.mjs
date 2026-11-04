/**
 * Pauses of the resolution clock: periods spent in `pending` or `resolved`.
 */

/**
 * @typedef {[number, number]} ClosedPause
 */

/**
 * Opens a pause `[now, null)`.
 * @param {TicketRecord} ticket
 * @param {number} now
 */
export function openPause(ticket, now) {
  ticket.pauses.push([now, null]);
}

/**
 * Closes the running pause, if any, at `now`.
 * @param {TicketRecord} ticket
 * @param {number} now
 */
export function closeRunningPause(ticket, now) {
  const last = ticket.pauses[ticket.pauses.length - 1];
  if (last !== undefined && last[1] === null) {
    last[1] = now;
  }
}

/**
 * The pauses as closed intervals, a running pause being closed at `now`.
 * @param {Array<[number, number | null]>} pauses
 * @param {number} now
 * @returns {ClosedPause[]}
 */
export function pausesClosedAt(pauses, now) {
  return pauses.map(([start, end]) => [start, end === null ? now : end]);
}

/**
 * The pauses that started strictly before `limit`.
 * @param {Array<[number, number | null]>} pauses
 * @param {number} limit
 * @returns {Array<[number, number | null]>}
 */
export function pausesStartedBefore(pauses, limit) {
  return pauses.filter(([start]) => start < limit);
}
