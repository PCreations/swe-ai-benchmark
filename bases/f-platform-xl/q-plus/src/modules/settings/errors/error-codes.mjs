/**
 * Error codes returned by the `settings` module.
 *
 * Every failed operation answers `{ ok: false, error: <code> }` with one of
 * these values and has no effect on the stored state.
 */

/** @typedef {'INVALID_ARGUMENT'|'NOT_FOUND'|'ALREADY_EXISTS'|'RESOURCE_EXHAUSTED'|'CONFLICT'|'FAILED_PRECONDITION'|'OUT_OF_RANGE'} SettingsErrorCode */

/** Enumeration of every documented error code. */
export const SETTINGS_ERROR_CODES = Object.freeze({
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  RESOURCE_EXHAUSTED: 'RESOURCE_EXHAUSTED',
  CONFLICT: 'CONFLICT',
  FAILED_PRECONDITION: 'FAILED_PRECONDITION',
  OUT_OF_RANGE: 'OUT_OF_RANGE',
});

/** Set view of the codes, used to recognise a known code quickly. */
export const KNOWN_SETTINGS_ERROR_CODES = Object.freeze(
  new Set(Object.values(SETTINGS_ERROR_CODES)),
);
