import { InventoryErrorCode, failureResponse } from './error-codes.mjs';

/**
 * Typed error raised by validators and services when a documented control
 * fails. It is caught at the operation boundary and turned into the failure
 * envelope. Services raise it strictly before mutating any state, which is
 * what guarantees "a failure has no effect".
 */
export class InventoryOperationError extends Error {
  /**
   * @param {string} code an {@link InventoryErrorCode}
   */
  constructor(code) {
    super(code);
    this.name = 'InventoryOperationError';
    this.code = code;
  }
}

/**
 * Raises an operation error with the given code.
 * @param {string} code
 * @returns {never}
 */
export function raiseInventoryError(code) {
  throw new InventoryOperationError(code);
}

/**
 * Raises `code` when `condition` is truthy. Reads as the documentation's
 * list of controls: `rejectWhen(exists, ALREADY_EXISTS)`.
 * @param {unknown} condition
 * @param {string} code
 */
export function rejectWhen(condition, code) {
  if (condition) {
    raiseInventoryError(code);
  }
}

/**
 * Raises INVALID_ARGUMENT when `condition` is truthy.
 * @param {unknown} condition
 */
export function rejectInvalidWhen(condition) {
  rejectWhen(condition, InventoryErrorCode.INVALID_ARGUMENT);
}

/**
 * Runs an operation body and converts a raised {@link InventoryOperationError}
 * into the failure envelope. Any other exception is a programming error and
 * propagates unchanged.
 * @param {() => object} body
 * @returns {object}
 */
export function runInventoryOperation(body) {
  try {
    return body();
  } catch (error) {
    if (error instanceof InventoryOperationError) {
      return failureResponse(error.code);
    }
    throw error;
  }
}
