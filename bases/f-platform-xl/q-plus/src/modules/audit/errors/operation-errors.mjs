/**
 * Error contract of each operation (§7). The handler table uses it to make sure an operation
 * never answers with an undocumented code: such an answer is a programming error, not a response.
 */
import { AUDIT_ERROR } from './error-codes.mjs';

const { INVALID_ARGUMENT, NOT_FOUND, ALREADY_EXISTS, FAILED_PRECONDITION, CONFLICT, OUT_OF_RANGE, RESOURCE_EXHAUSTED } = AUDIT_ERROR;

/**
 * Documented codes by operation verb.
 * @type {Readonly<Record<string, readonly string[]>>}
 */
export const AUDIT_OPERATION_ERRORS = Object.freeze({
  append: Object.freeze([INVALID_ARGUMENT, CONFLICT, FAILED_PRECONDITION, RESOURCE_EXHAUSTED]),
  append_batch: Object.freeze([INVALID_ARGUMENT, CONFLICT, FAILED_PRECONDITION, RESOURCE_EXHAUSTED]),
  get: Object.freeze([INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION]),
  query: Object.freeze([INVALID_ARGUMENT, OUT_OF_RANGE]),
  count: Object.freeze([INVALID_ARGUMENT, OUT_OF_RANGE]),
  export: Object.freeze([INVALID_ARGUMENT, OUT_OF_RANGE, RESOURCE_EXHAUSTED]),
  verify: Object.freeze([INVALID_ARGUMENT, OUT_OF_RANGE]),
  verify_chain: Object.freeze([INVALID_ARGUMENT]),
  set_retention: Object.freeze([INVALID_ARGUMENT]),
  purge: Object.freeze([INVALID_ARGUMENT, FAILED_PRECONDITION]),
  place_hold: Object.freeze([INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED]),
  release_hold: Object.freeze([INVALID_ARGUMENT, NOT_FOUND]),
  stats: Object.freeze([INVALID_ARGUMENT]),
});

/**
 * Whether an operation may answer with a code.
 * @param {string} verb
 * @param {string} code
 * @returns {boolean}
 */
export function isDocumentedAuditError(verb, code) {
  return (AUDIT_OPERATION_ERRORS[verb] ?? []).includes(code);
}

/**
 * Throws a programming error when a code is outside the contract of an operation.
 * @param {string} verb
 * @param {string} code
 */
export function assertDocumentedAuditError(verb, code) {
  if (!isDocumentedAuditError(verb, code)) {
    throw new Error(`audit.${verb} must not answer ${code}`);
  }
}
