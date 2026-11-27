/**
 * Execution of one audit operation: typed errors become documented failure responses (checked
 * against the operation contract), successful writes mark the state dirty, and any other error is
 * a programming error that propagates.
 */
import { auditErrorResponse, isAuditError } from '../errors/audit-error.mjs';
import { assertDocumentedAuditError } from '../errors/operation-errors.mjs';

/**
 * @typedef {object} AuditOperation
 * @property {string} verb
 * @property {(store: object, args: unknown, request: object) => object} service
 * @property {boolean} writes
 */

/**
 * @typedef {object} AuditRuntime
 * @property {AuditStore} store
 * @property {() => void} markDirty
 */

/**
 * Converts a thrown value into a response, or rethrows it.
 * @param {string} verb
 * @param {unknown} error
 * @returns {{ok: false, error: string}}
 */
export function failureOf(verb, error) {
  if (!isAuditError(error)) {
    throw error;
  }
  assertDocumentedAuditError(verb, error.code);
  return auditErrorResponse(error);
}

/**
 * Runs one operation.
 * @param {AuditOperation} operation
 * @param {AuditRuntime} runtime
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function runAuditOperation(operation, runtime, args, request) {
  let response;
  try {
    response = operation.service(runtime.store, args, request);
  } catch (error) {
    return failureOf(operation.verb, error);
  }
  if (operation.writes) {
    runtime.markDirty();
  }
  return response;
}
