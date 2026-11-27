/**
 * Operation error codes of the imports module (doc §9).
 *
 * These are the only codes an `imports.<verb>` operation answers with.
 * Row-level codes (`invalid_money`, `inventory:NOT_FOUND`, …) are never
 * operation responses: they only appear inside reports (doc §6.3).
 */
export const ImportsErrorCode = Object.freeze({
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  CONFLICT: 'CONFLICT',
  FAILED_PRECONDITION: 'FAILED_PRECONDITION',
  RESOURCE_EXHAUSTED: 'RESOURCE_EXHAUSTED',
});

/**
 * Failure envelope `{ ok: false, error }`, with no other key.
 * @param {string} code
 * @returns {{ ok: false, error: string }}
 */
export function importsFailure(code) {
  return { ok: false, error: code };
}

/**
 * Success envelope `{ ok: true, ...payload }`.
 * @param {object} payload
 * @returns {object}
 */
export function importsSuccess(payload) {
  return { ok: true, ...payload };
}
