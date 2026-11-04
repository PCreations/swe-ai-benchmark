import { ERROR_CODES } from './error-codes.mjs';

/**
 * Typed failure raised by validation, resolution and business checks.
 * Handlers convert it into `{ ok: false, error: code }`.
 */
export class ReportsError extends Error {
  /** @param {string} code one of ERROR_CODES */
  constructor(code) {
    super(code);
    this.name = 'ReportsError';
    this.code = code;
  }
}

/** @returns {never} */
export function failInvalidArgument() {
  throw new ReportsError(ERROR_CODES.INVALID_ARGUMENT);
}

/** @returns {never} */
export function failOutOfRange() {
  throw new ReportsError(ERROR_CODES.OUT_OF_RANGE);
}

/** @returns {never} */
export function failNotFound() {
  throw new ReportsError(ERROR_CODES.NOT_FOUND);
}

/** @returns {never} */
export function failAlreadyExists() {
  throw new ReportsError(ERROR_CODES.ALREADY_EXISTS);
}

/** @returns {never} */
export function failResourceExhausted() {
  throw new ReportsError(ERROR_CODES.RESOURCE_EXHAUSTED);
}

/** Throws INVALID_ARGUMENT unless the condition holds. */
export function requireArgument(condition) {
  if (!condition) failInvalidArgument();
}

/**
 * Builds the protocol failure response for a code.
 * @returns {{ ok: false, error: string }}
 */
export function failureResponse(code) {
  return { ok: false, error: code };
}

/**
 * Runs `operation` and converts a ReportsError into a failure response.
 * Any other exception is a programming error and is rethrown.
 */
export function captureFailure(operation) {
  try {
    return operation();
  } catch (error) {
    if (error instanceof ReportsError) return failureResponse(error.code);
    throw error;
  }
}
