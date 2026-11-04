/**
 * Error codes of the audit module (§7). A failing operation answers `{ ok: false, error }` with
 * exactly one of them.
 */

/** @typedef {'INVALID_ARGUMENT'|'NOT_FOUND'|'ALREADY_EXISTS'|'FAILED_PRECONDITION'|'CONFLICT'|'OUT_OF_RANGE'|'RESOURCE_EXHAUSTED'} AuditErrorCode */

/**
 * The closed set of codes.
 * @type {Readonly<Record<AuditErrorCode, AuditErrorCode>>}
 */
export const AUDIT_ERROR = Object.freeze({
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  FAILED_PRECONDITION: 'FAILED_PRECONDITION',
  CONFLICT: 'CONFLICT',
  OUT_OF_RANGE: 'OUT_OF_RANGE',
  RESOURCE_EXHAUSTED: 'RESOURCE_EXHAUSTED',
});

/** @type {readonly AuditErrorCode[]} */
export const AUDIT_ERROR_LIST = Object.freeze(Object.values(AUDIT_ERROR));

/**
 * @param {unknown} code
 * @returns {code is AuditErrorCode}
 */
export function isAuditErrorCode(code) {
  return AUDIT_ERROR_LIST.includes(code);
}
