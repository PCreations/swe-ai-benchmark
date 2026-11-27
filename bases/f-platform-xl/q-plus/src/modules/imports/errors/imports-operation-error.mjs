import { ImportsErrorCode, importsFailure } from './imports-error-codes.mjs';

/**
 * Typed control failure of an imports operation. Raised strictly before any
 * mutation, then converted to the failure envelope at the operation
 * boundary, so that a failure never has an effect.
 */
export class ImportsOperationError extends Error {
  /**
   * @param {string} code an {@link ImportsErrorCode}
   */
  constructor(code) {
    super(code);
    this.name = 'ImportsOperationError';
    this.code = code;
  }
}

/**
 * Raises `code` when `condition` is truthy.
 * @param {unknown} condition
 * @param {string} code
 */
export function rejectImportWhen(condition, code) {
  if (condition) {
    throw new ImportsOperationError(code);
  }
}

/**
 * Raises INVALID_ARGUMENT when `condition` is truthy.
 * @param {unknown} condition
 */
export function rejectMalformedWhen(condition) {
  rejectImportWhen(condition, ImportsErrorCode.INVALID_ARGUMENT);
}

/**
 * Returns `value`, or raises NOT_FOUND when it is undefined.
 * @template T
 * @param {T | undefined} value
 * @returns {T}
 */
export function foundOrReject(value) {
  rejectImportWhen(value === undefined, ImportsErrorCode.NOT_FOUND);
  return value;
}

/**
 * Runs an operation body, converting a raised {@link ImportsOperationError}
 * into the failure envelope; other exceptions propagate.
 * @param {() => object} body
 * @returns {object}
 */
export function runImportsOperation(body) {
  try {
    return body();
  } catch (error) {
    if (error instanceof ImportsOperationError) {
      return importsFailure(error.code);
    }
    throw error;
  }
}
