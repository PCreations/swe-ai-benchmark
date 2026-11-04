import { isNotificationError } from '../errors/notification-error.mjs';
import { failure } from '../format/envelopes.mjs';

/**
 * Boundary between the host protocol and the use cases: business errors
 * become `{ ok: false, error }`; any other exception is a defect and
 * propagates.
 *
 * @typedef {{ at: string, id?: string, period?: string, op?: string, args?: unknown }} NotificationRequest
 * @typedef {(args: unknown, request: NotificationRequest) => Record<string, unknown>} NotificationHandler
 */

/**
 * @param {() => Record<string, unknown>} work
 * @returns {Record<string, unknown>}
 */
export function guardOperation(work) {
  try {
    return work();
  } catch (error) {
    if (isNotificationError(error)) return failure(error.code);
    throw error;
  }
}

/**
 * @param {object} context
 * @param {(context: object, args: unknown, request: NotificationRequest) => Record<string, unknown>} useCase
 * @returns {NotificationHandler}
 */
export function toHandler(context, useCase) {
  return (args, request) => guardOperation(() => useCase(context, args, request ?? {}));
}
