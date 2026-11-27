/**
 * Typed errors of the crm module.
 *
 * Every documented failure is an `{ ok: false, error: <CODE> }` response. Inside the module the
 * services signal a failure by throwing a {@link CrmError}; the operation runner converts it into
 * the response. Because every check happens before the first mutation, throwing is always free
 * of side effects on the state (doc §2.1).
 */

/** The error codes listed in the doc §8. */
export const CRM_ERROR_CODES = Object.freeze({
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  CONFLICT: 'CONFLICT',
  FAILED_PRECONDITION: 'FAILED_PRECONDITION',
  OUT_OF_RANGE: 'OUT_OF_RANGE',
});

/**
 * A documented business failure carrying one of {@link CRM_ERROR_CODES}.
 */
export class CrmError extends Error {
  /**
   * @param {string} code one of the documented error codes
   */
  constructor(code) {
    super(code);
    this.name = 'CrmError';
    this.code = code;
  }
}

/** Throws a {@link CrmError} with the given code. */
export function raiseCrmError(code) {
  throw new CrmError(code);
}

/**
 * Throws a {@link CrmError} with `code` unless `condition` holds.
 * @param {boolean} condition the expected situation
 * @param {string} code the error raised when the condition does not hold
 */
export function ensureCrm(condition, code) {
  if (!condition) {
    raiseCrmError(code);
  }
}

/** Shorthand for an INVALID_ARGUMENT guard, the most frequent check of the module. */
export function ensureValidArgument(condition) {
  ensureCrm(condition, CRM_ERROR_CODES.INVALID_ARGUMENT);
}

/**
 * Tells whether a thrown value is a documented crm failure (as opposed to a programming error,
 * which must keep propagating).
 * @param {unknown} thrown
 * @returns {boolean}
 */
export function isCrmError(thrown) {
  return thrown instanceof CrmError;
}
