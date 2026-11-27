/**
 * Error codes returned by the `notifications` module (§8).
 *
 * Every failed operation answers `{ ok: false, error: <code> }` and has no
 * effect.
 */
export const NOTIFICATION_ERROR_CODES = Object.freeze({
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  CONFLICT: 'CONFLICT',
  FAILED_PRECONDITION: 'FAILED_PRECONDITION',
});

/** Set view of the documented codes. */
export const DOCUMENTED_NOTIFICATION_CODES = Object.freeze(
  new Set(Object.values(NOTIFICATION_ERROR_CODES)),
);
