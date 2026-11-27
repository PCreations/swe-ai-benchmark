/**
 * Operation error codes returned by the inventory module (doc §6).
 *
 * Every failed operation answers `{ ok: false, error: <code> }` and has no
 * effect at all. The codes are frozen string constants so that typos are
 * caught by reference rather than discovered at run time.
 */
export const InventoryErrorCode = Object.freeze({
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  CONFLICT: 'CONFLICT',
  FAILED_PRECONDITION: 'FAILED_PRECONDITION',
  OUT_OF_RANGE: 'OUT_OF_RANGE',
});

/**
 * Builds the failure envelope. The envelope never carries any other key.
 * @param {string} code one of {@link InventoryErrorCode}
 * @returns {{ ok: false, error: string }}
 */
export function failureResponse(code) {
  return { ok: false, error: code };
}

/**
 * Builds a success envelope from the payload keys of an operation.
 * @param {object} payload keys that follow `ok: true`
 * @returns {object}
 */
export function successResponse(payload) {
  return { ok: true, ...payload };
}
