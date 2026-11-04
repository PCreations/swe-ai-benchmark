import { executeReportCall } from '../application/report-execution.mjs';
import { failNotFound } from '../shared/reports-error.mjs';
import { optionalField, requiredField } from '../validation/field-schema.mjs';
import { validateObject } from '../validation/object-validator.mjs';
import { DEFINITION_ID_TYPE, FORMAT_TYPE, LIMIT_TYPE, ORG_TYPE, REPORT_CURSOR_TYPE } from '../validation/scalar-types.mjs';
import { composeDefinitionCall, requireComposableCall } from './composed-call.mjs';
import { definitionAfterRun } from './definition-record.mjs';

/** `reports.run_saved` (doc §6.3). */

export const RUN_SAVED_SPECS = Object.freeze([
  requiredField('org', ORG_TYPE),
  requiredField('definition_id', DEFINITION_ID_TYPE),
  optionalField('format', FORMAT_TYPE, 'json'),
  optionalField('limit', LIMIT_TYPE),
  optionalField('cursor', REPORT_CURSOR_TYPE),
]);

/**
 * Records a manual execution and updates the definition statistics.
 * @param {{ at: string, row_count: number }} outcome
 * @returns {string} the run identifier
 */
export function recordManualRun(repository, org, definition, outcome) {
  const run = repository.appendRun(org, definition, {
    trigger: 'manual',
    scheduled_for: null,
    at: outcome.at,
    error: null,
    row_count: outcome.row_count,
  });
  repository.putDefinition(org, definitionAfterRun(definition, outcome.at));
  return run.run_id;
}

/** @returns {object} the report response plus definition_id, version and run_id */
export function runSaved(repository, openSources, args, at) {
  const { values, present } = validateObject(args, RUN_SAVED_SPECS);
  const definition = repository.definition(values.org, values.definition_id);
  if (definition === null) failNotFound();
  const { descriptor, call } = composeDefinitionCall(definition, values);
  requireComposableCall(descriptor, { format: values.format, hasPaging: present.has('limit') || present.has('cursor') });
  const response = executeReportCall(descriptor, call, at, openSources());
  const runId =
    values.cursor === null ? recordManualRun(repository, values.org, definition, { at, row_count: response.row_count }) : null;
  return { ...response, definition_id: definition.definition_id, version: definition.version, run_id: runId };
}
