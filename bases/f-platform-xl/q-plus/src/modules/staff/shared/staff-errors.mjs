/**
 * Typed errors of the staff module.
 *
 * A documented refusal is raised as a {@link StaffError}; the handler registry
 * converts it into `{ ok: false, error: <code> }`. Other exceptions are bugs
 * and propagate untouched.
 */

/** The error codes a staff operation may answer with. */
export const STAFF_ERROR_CODES = Object.freeze({
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  CONFLICT: 'CONFLICT',
  FAILED_PRECONDITION: 'FAILED_PRECONDITION',
  RESOURCE_EXHAUSTED: 'RESOURCE_EXHAUSTED',
  OUT_OF_RANGE: 'OUT_OF_RANGE',
});

/** A documented refusal of a staff operation. */
export class StaffError extends Error {
  /**
   * @param {string} code one of {@link STAFF_ERROR_CODES}
   * @param {string} [detail] debugging text, never sent to the caller
   */
  constructor(code, detail = '') {
    super(detail ? `${code}: ${detail}` : code);
    this.name = 'StaffError';
    this.code = code;
  }
}

/**
 * @param {unknown} error
 * @returns {error is StaffError}
 */
export function isStaffError(error) {
  return error instanceof StaffError;
}

/**
 * Raises `INVALID_ARGUMENT`.
 * @param {string} [detail]
 * @returns {never}
 */
export function invalidArgument(detail) {
  throw new StaffError(STAFF_ERROR_CODES.INVALID_ARGUMENT, detail);
}

/**
 * Raises `code` when `condition` holds.
 * @param {boolean} condition
 * @param {string} code
 * @param {string} [detail]
 */
export function failWhen(condition, code, detail) {
  if (condition) {
    throw new StaffError(code, detail);
  }
}

/**
 * The protocol failure response of a documented error.
 * @param {StaffError} error
 * @returns {{ ok: false, error: string }}
 */
export function staffFailure(error) {
  return { ok: false, error: error.code };
}
