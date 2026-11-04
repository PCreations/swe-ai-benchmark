/**
 * Typed errors of the audit module. Checks throw an {@link AuditError}; the handler table turns it
 * into the documented failure response. Every check precedes every mutation, so a thrown error
 * leaves the state untouched.
 */
import { AUDIT_ERROR, isAuditErrorCode } from './error-codes.mjs';

/** A documented failure. */
export class AuditError extends Error {
  /**
   * @param {AuditErrorCode} code
   * @param {string} [detail] diagnostic text, never part of a response
   */
  constructor(code, detail = '') {
    if (!isAuditErrorCode(code)) {
      throw new TypeError(`unknown audit error code: ${String(code)}`);
    }
    super(detail === '' ? code : `${code}: ${detail}`);
    this.name = 'AuditError';
    this.code = code;
    this.detail = detail;
  }
}

/** @param {string} [detail] @returns {AuditError} */
export function invalidAuditArgument(detail) {
  return new AuditError(AUDIT_ERROR.INVALID_ARGUMENT, detail);
}

/** @param {string} [detail] @returns {AuditError} */
export function auditNotFound(detail) {
  return new AuditError(AUDIT_ERROR.NOT_FOUND, detail);
}

/** @param {string} [detail] @returns {AuditError} */
export function auditAlreadyExists(detail) {
  return new AuditError(AUDIT_ERROR.ALREADY_EXISTS, detail);
}

/** @param {string} [detail] @returns {AuditError} */
export function auditFailedPrecondition(detail) {
  return new AuditError(AUDIT_ERROR.FAILED_PRECONDITION, detail);
}

/** @param {string} [detail] @returns {AuditError} */
export function auditConflict(detail) {
  return new AuditError(AUDIT_ERROR.CONFLICT, detail);
}

/** @param {string} [detail] @returns {AuditError} */
export function auditOutOfRange(detail) {
  return new AuditError(AUDIT_ERROR.OUT_OF_RANGE, detail);
}

/** @param {string} [detail] @returns {AuditError} */
export function auditResourceExhausted(detail) {
  return new AuditError(AUDIT_ERROR.RESOURCE_EXHAUSTED, detail);
}

/**
 * @param {unknown} value
 * @returns {value is AuditError}
 */
export function isAuditError(value) {
  return value instanceof AuditError;
}

/**
 * @param {AuditError} error
 * @returns {{ ok: false, error: string }}
 */
export function auditErrorResponse(error) {
  return { ok: false, error: error.code };
}
