import { NOTIFICATION_ERROR_CODES, DOCUMENTED_NOTIFICATION_CODES } from './error-codes.mjs';

/**
 * Typed business error of the `notifications` module. Use cases throw it,
 * the operation runner converts it into `{ ok: false, error }`.
 */
export class NotificationError extends Error {
  /**
   * @param {string} code one of {@link NOTIFICATION_ERROR_CODES}
   * @param {string} [detail] developer oriented explanation, never returned
   */
  constructor(code, detail = '') {
    super(detail ? `${code}: ${detail}` : code);
    this.name = 'NotificationError';
    this.code = code;
    this.detail = detail;
  }
}

/**
 * @param {unknown} error
 * @returns {boolean}
 */
export function isNotificationError(error) {
  return error instanceof NotificationError && DOCUMENTED_NOTIFICATION_CODES.has(error.code);
}

/** @param {string} [detail] */
export function invalidArgument(detail) {
  return new NotificationError(NOTIFICATION_ERROR_CODES.INVALID_ARGUMENT, detail);
}

/** @param {string} [detail] */
export function notFound(detail) {
  return new NotificationError(NOTIFICATION_ERROR_CODES.NOT_FOUND, detail);
}

/** @param {string} [detail] */
export function alreadyExists(detail) {
  return new NotificationError(NOTIFICATION_ERROR_CODES.ALREADY_EXISTS, detail);
}

/** @param {string} [detail] */
export function conflict(detail) {
  return new NotificationError(NOTIFICATION_ERROR_CODES.CONFLICT, detail);
}

/** @param {string} [detail] */
export function failedPrecondition(detail) {
  return new NotificationError(NOTIFICATION_ERROR_CODES.FAILED_PRECONDITION, detail);
}
