import { captureFailure } from '../shared/reports-error.mjs';
import { REPORT_DESCRIPTORS } from '../reports/report-registry.mjs';
import { validateReportCall } from '../validation/report-call.mjs';
import { executeReportCall } from './report-execution.mjs';

/**
 * Protocol handlers of the eight report operations (doc §5). Reports have
 * no effect at all.
 */

/**
 * Handler of one report operation.
 * @returns {(args: unknown, request: { at: string }) => object}
 */
export function reportHandler(descriptor, openSources) {
  return (args, request) =>
    captureFailure(() => executeReportCall(descriptor, validateReportCall(descriptor, args), request.at, openSources()));
}

/** Handlers keyed by operation name `reports.<name>`. */
export function buildReportHandlers(openSources) {
  const handlers = {};
  for (const descriptor of REPORT_DESCRIPTORS) {
    handlers[`reports.${descriptor.name}`] = reportHandler(descriptor, openSources);
  }
  return handlers;
}
