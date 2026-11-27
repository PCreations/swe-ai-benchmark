/**
 * Typed errors of the ledger module.
 *
 * Validation and business checks throw a {@link LedgerError}; the handler table converts it into
 * the documented `{ ok: false, error }` response. Because every check runs before any mutation,
 * throwing guarantees that an error has no effect on the state.
 */
import { LEDGER_ERROR, isLedgerErrorCode } from './error-codes.mjs';

/** A business or validation failure carrying one documented error code. */
export class LedgerError extends Error {
  /**
   * @param {LedgerErrorCode} code documented error code
   * @param {string} [detail] human readable explanation (never part of the response)
   */
  constructor(code, detail = '') {
    if (!isLedgerErrorCode(code)) {
      throw new TypeError(`unknown ledger error code: ${String(code)}`);
    }
    super(detail === '' ? code : `${code}: ${detail}`);
    this.name = 'LedgerError';
    this.code = code;
    this.detail = detail;
  }
}

/** @param {string} [detail] @returns {LedgerError} */
export function invalidArgument(detail) {
  return new LedgerError(LEDGER_ERROR.INVALID_ARGUMENT, detail);
}

/** @param {string} [detail] @returns {LedgerError} */
export function notFound(detail) {
  return new LedgerError(LEDGER_ERROR.NOT_FOUND, detail);
}

/** @param {string} [detail] @returns {LedgerError} */
export function alreadyExists(detail) {
  return new LedgerError(LEDGER_ERROR.ALREADY_EXISTS, detail);
}

/** @param {string} [detail] @returns {LedgerError} */
export function failedPrecondition(detail) {
  return new LedgerError(LEDGER_ERROR.FAILED_PRECONDITION, detail);
}

/** @param {string} [detail] @returns {LedgerError} */
export function conflict(detail) {
  return new LedgerError(LEDGER_ERROR.CONFLICT, detail);
}

/** @param {string} [detail] @returns {LedgerError} */
export function outOfRange(detail) {
  return new LedgerError(LEDGER_ERROR.OUT_OF_RANGE, detail);
}

/** @param {string} [detail] @returns {LedgerError} */
export function resourceExhausted(detail) {
  return new LedgerError(LEDGER_ERROR.RESOURCE_EXHAUSTED, detail);
}

/**
 * @param {unknown} value
 * @returns {value is LedgerError}
 */
export function isLedgerError(value) {
  return value instanceof LedgerError;
}

/**
 * Maps a ledger error to the documented failure response.
 * @param {LedgerError} error
 * @returns {{ ok: false, error: string }}
 */
export function toErrorResponse(error) {
  return { ok: false, error: error.code };
}
