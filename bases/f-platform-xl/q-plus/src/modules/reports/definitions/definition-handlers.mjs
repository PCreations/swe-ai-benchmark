import { captureFailure } from '../shared/reports-error.mjs';
import { listHistory } from './history.mjs';
import { listDefinitions } from './list-definitions.mjs';
import { runDue } from './run-due.mjs';
import { runSaved } from './run-saved.mjs';
import { saveDefinition } from './save-definition.mjs';

/**
 * Protocol handlers of the definition, scheduling and history operations
 * (doc §6). Writes call `markDirty` only after a successful effect.
 */

/**
 * Wraps a writing operation: failure responses never mark the state dirty.
 * @param {Function} operation (args, at) => response
 * @returns {(args: unknown, request: { at: string }) => object}
 */
export function writingHandler(operation, markDirty) {
  return (args, request) => {
    const response = captureFailure(() => operation(args, request.at));
    if (response.ok) markDirty();
    return response;
  };
}

export function buildDefinitionHandlers(repository, openSources, markDirty) {
  return {
    'reports.save_definition': writingHandler((args, at) => saveDefinition(repository, args, at), markDirty),
    'reports.list_definitions': (args) => captureFailure(() => listDefinitions(repository, args)),
    'reports.run_saved': writingHandler((args, at) => runSaved(repository, openSources, args, at), markDirty),
    'reports.run_due': writingHandler((args, at) => runDue(repository, openSources, args, at), markDirty),
    'reports.history': (args) => captureFailure(() => listHistory(repository, args)),
  };
}
