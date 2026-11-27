/**
 * Builds the handler table of the module from the operation catalog: each handler runs its
 * service, converts documented failures into `{ ok: false, error }`, and marks the state dirty
 * after a successful write.
 */
import { isCrmError } from '../shared/errors.mjs';
import { failureResponse } from '../shared/responses.mjs';
import { CRM_OPERATIONS } from './operation-catalog.mjs';

/**
 * Runs a service, turning a thrown CrmError into a failure response. Any other exception is a
 * programming error and keeps propagating.
 * @param {() => object} run
 * @returns {object}
 */
export function runGuarded(run) {
  try {
    return run();
  } catch (thrown) {
    if (isCrmError(thrown)) {
      return failureResponse(thrown.code);
    }
    throw thrown;
  }
}

/**
 * Executes one operation for one request.
 * @param {CrmOperation} operation
 * @param {CrmStore} store
 * @param {unknown} args
 * @param {{ at: string }} request
 * @param {() => void} markDirty
 * @returns {object}
 */
export function invokeOperation(operation, store, args, request, markDirty) {
  const response = runGuarded(() => operation.execute(store, args, request.at));
  if (operation.writes && response.ok) {
    markDirty();
  }
  return response;
}

/**
 * Builds the `handlers` object of the module contract.
 * @param {CrmStore} store
 * @param {() => void} markDirty
 * @returns {Record<string, (args: unknown, request: { at: string }) => object>}
 */
export function buildCrmHandlers(store, markDirty) {
  const handlers = {};
  for (const operation of CRM_OPERATIONS) {
    handlers[operation.name] = (args, request) => invokeOperation(operation, store, args, request, markDirty);
  }
  return handlers;
}
