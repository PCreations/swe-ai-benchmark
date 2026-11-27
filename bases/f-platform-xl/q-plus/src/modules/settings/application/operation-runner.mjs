import { isSettingsError } from '../errors/settings-error.mjs';
import { errorResponse } from '../format/responses.mjs';

/**
 * Turns a use case into a handler: documented business errors become
 * `{ ok: false, error }`, anything else is a programming error and is
 * re-thrown so that it is never silently hidden.
 *
 * @typedef {{ id?: string, period?: string, at: string, op?: string, args?: unknown }} SettingsRequest
 * @typedef {(args: unknown, request: SettingsRequest) => Record<string, unknown>} SettingsHandler
 */

/**
 * @param {() => Record<string, unknown>} work
 * @returns {Record<string, unknown>}
 */
export function runOperation(work) {
  try {
    return work();
  } catch (error) {
    if (isSettingsError(error)) return errorResponse(error.code);
    throw error;
  }
}

/**
 * Binds a use case `(context, args, request) => response` to a context.
 * @param {object} context
 * @param {(context: object, args: unknown, request: SettingsRequest) => Record<string, unknown>} useCase
 * @returns {SettingsHandler}
 */
export function bindUseCase(context, useCase) {
  return (args, request) => runOperation(() => useCase(context, args, request ?? {}));
}
