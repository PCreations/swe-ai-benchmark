import { buildCsvEnvelope, buildJsonEnvelope } from '../format/report-envelope.mjs';
import { requireCursorWithinRows } from '../format/pagination.mjs';
import { resolveParams } from '../validation/param-resolution.mjs';

/**
 * Execution of a validated report call: steps 2 to 5 of §2.9, then rendering.
 * Shared by the direct report operations, `run_saved` and `run_due`.
 */

/**
 * Resolves the parameters and runs the business checks (steps 2 to 4).
 * @param {{ org: string, at: string }} context
 * @returns {object} resolved params
 */
export function prepareReportParams(descriptor, call, sources, context) {
  const params = resolveParams(descriptor.paramSpecs, call.paramValues, context.at);
  descriptor.checkRanges(params);
  descriptor.checkEntities(params, sources, context);
  return params;
}

/**
 * Executes a report call and builds its response (doc §2.8).
 * Throws a ReportsError (OUT_OF_RANGE, NOT_FOUND) when a check fails.
 *
 * @param {string} at request instant
 * @param {object} sources data sources of the four read modules
 * @returns {object} the success response
 */
export function executeReportCall(descriptor, call, at, sources) {
  const context = { org: call.org, at };
  const params = prepareReportParams(descriptor, call, sources, context);
  const result = descriptor.compute(params, sources, context);
  if (call.format === 'csv') return buildCsvEnvelope(descriptor, params, result, at);
  requireCursorWithinRows(call.cursor, result.rows.length);
  return buildJsonEnvelope(descriptor, call, params, result, at);
}
