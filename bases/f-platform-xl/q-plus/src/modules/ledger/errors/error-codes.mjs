/**
 * Error codes of the ledger module.
 *
 * Every failing operation answers `{ ok: false, error: <code> }` with exactly one of these codes.
 * The list is closed: the documentation (§5) fixes which code each operation may return.
 */

/** @typedef {'INVALID_ARGUMENT'|'NOT_FOUND'|'ALREADY_EXISTS'|'FAILED_PRECONDITION'|'CONFLICT'|'OUT_OF_RANGE'|'RESOURCE_EXHAUSTED'} LedgerErrorCode */

/**
 * The closed set of error codes, keyed by themselves for readable call sites.
 * @type {Readonly<Record<LedgerErrorCode, LedgerErrorCode>>}
 */
export const LEDGER_ERROR = Object.freeze({
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  FAILED_PRECONDITION: 'FAILED_PRECONDITION',
  CONFLICT: 'CONFLICT',
  OUT_OF_RANGE: 'OUT_OF_RANGE',
  RESOURCE_EXHAUSTED: 'RESOURCE_EXHAUSTED',
});

/**
 * All known codes, as a list.
 * @type {readonly LedgerErrorCode[]}
 */
export const LEDGER_ERROR_LIST = Object.freeze(Object.values(LEDGER_ERROR));

/**
 * Tells whether a value is one of the documented error codes.
 * @param {unknown} code
 * @returns {code is LedgerErrorCode}
 */
export function isLedgerErrorCode(code) {
  return LEDGER_ERROR_LIST.includes(code);
}
