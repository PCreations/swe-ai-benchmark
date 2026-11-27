/**
 * Delivery state machine (§3.3):
 *
 *     sent            final (inapp may additionally get read_at)
 *     deferred        --flush--> sent       --cancel--> cancelled
 *     digest_pending  --flush--> digested   --cancel--> cancelled
 */

export const SENT = 'sent';
export const DEFERRED = 'deferred';
export const DIGEST_PENDING = 'digest_pending';
export const DIGESTED = 'digested';
export const CANCELLED = 'cancelled';

/** States that `cancel` can leave. */
export const CANCELLABLE_STATES = Object.freeze([DEFERRED, DIGEST_PENDING]);

/**
 * @param {string} status
 * @returns {boolean}
 */
export function isCancellable(status) {
  return CANCELLABLE_STATES.includes(status);
}
