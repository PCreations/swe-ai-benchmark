import { SETTINGS_ERROR_CODES, KNOWN_SETTINGS_ERROR_CODES } from './error-codes.mjs';

/**
 * Typed business error of the `settings` module.
 *
 * Use cases throw it; the operation runner turns it into the documented
 * `{ ok: false, error }` response. The optional `detail` is for developers
 * only and never leaves the module.
 */
export class SettingsError extends Error {
  /**
   * @param {string} code one of {@link SETTINGS_ERROR_CODES}
   * @param {string} [detail] human readable explanation
   */
  constructor(code, detail = '') {
    super(detail ? `${code}: ${detail}` : code);
    this.name = 'SettingsError';
    this.code = code;
    this.detail = detail;
  }
}

/**
 * Tells whether a thrown value is a documented business error.
 * @param {unknown} error
 * @returns {boolean}
 */
export function isSettingsError(error) {
  return error instanceof SettingsError && KNOWN_SETTINGS_ERROR_CODES.has(error.code);
}

/** @param {string} [detail] */
export function invalidArgument(detail) {
  return new SettingsError(SETTINGS_ERROR_CODES.INVALID_ARGUMENT, detail);
}

/** @param {string} [detail] */
export function notFound(detail) {
  return new SettingsError(SETTINGS_ERROR_CODES.NOT_FOUND, detail);
}

/** @param {string} [detail] */
export function alreadyExists(detail) {
  return new SettingsError(SETTINGS_ERROR_CODES.ALREADY_EXISTS, detail);
}

/** @param {string} [detail] */
export function resourceExhausted(detail) {
  return new SettingsError(SETTINGS_ERROR_CODES.RESOURCE_EXHAUSTED, detail);
}

/** @param {string} [detail] */
export function conflict(detail) {
  return new SettingsError(SETTINGS_ERROR_CODES.CONFLICT, detail);
}

/** @param {string} [detail] */
export function failedPrecondition(detail) {
  return new SettingsError(SETTINGS_ERROR_CODES.FAILED_PRECONDITION, detail);
}

/** @param {string} [detail] */
export function outOfRange(detail) {
  return new SettingsError(SETTINGS_ERROR_CODES.OUT_OF_RANGE, detail);
}
