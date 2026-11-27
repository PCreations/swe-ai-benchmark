/**
 * Typed errors of the support module.
 *
 * Every refusal documented by the module is raised as a {@link SupportError}
 * carrying one of the codes of {@link SUPPORT_ERROR_CODES}; the handler
 * registry turns it into `{ ok: false, error: <code> }`. Any other exception is
 * a programming error and is never converted.
 */

/** The error codes a support operation may answer with. */
export const SUPPORT_ERROR_CODES = Object.freeze({
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  CONFLICT: 'CONFLICT',
  FAILED_PRECONDITION: 'FAILED_PRECONDITION',
  RESOURCE_EXHAUSTED: 'RESOURCE_EXHAUSTED',
  OUT_OF_RANGE: 'OUT_OF_RANGE',
});

/**
 * Each code under its own name, imported by the command files instead of
 * destructured locally (one declaration per code for the whole module).
 */
export const {
  INVALID_ARGUMENT,
  NOT_FOUND,
  ALREADY_EXISTS,
  CONFLICT,
  FAILED_PRECONDITION,
  RESOURCE_EXHAUSTED,
  OUT_OF_RANGE,
} = SUPPORT_ERROR_CODES;

/** A documented refusal of a support operation. */
export class SupportError extends Error {
  /**
   * @param {string} code one of {@link SUPPORT_ERROR_CODES}
   * @param {string} [detail] free text for debugging, never sent to the caller
   */
  constructor(code, detail = '') {
    super(detail ? `${code}: ${detail}` : code);
    this.name = 'SupportError';
    this.code = code;
  }
}

/**
 * @param {unknown} error
 * @returns {error is SupportError}
 */
export function isSupportError(error) {
  return error instanceof SupportError;
}

/**
 * Raises `INVALID_ARGUMENT`.
 * @param {string} [detail]
 * @returns {never}
 */
export function rejectArgument(detail) {
  throw new SupportError(SUPPORT_ERROR_CODES.INVALID_ARGUMENT, detail);
}

/**
 * Raises the given documented code.
 * @param {string} code
 * @param {string} [detail]
 * @returns {never}
 */
export function refuse(code, detail) {
  throw new SupportError(code, detail);
}

/**
 * Raises `code` when `condition` holds.
 * @param {boolean} condition
 * @param {string} code
 * @param {string} [detail]
 */
export function refuseWhen(condition, code, detail) {
  if (condition) {
    refuse(code, detail);
  }
}

/**
 * Converts a documented error into the protocol failure response.
 * @param {SupportError} error
 * @returns {{ ok: false, error: string }}
 */
export function toFailureResponse(error) {
  return { ok: false, error: error.code };
}
