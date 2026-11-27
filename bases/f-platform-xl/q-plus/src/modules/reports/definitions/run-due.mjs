import { executeReportCall } from '../application/report-execution.mjs';
import { ReportsError } from '../shared/reports-error.mjs';
import { compareCodePoints } from '../shared/ordering.mjs';
import { optionalField, requiredField } from '../validation/field-schema.mjs';
import { validateObject } from '../validation/object-validator.mjs';
import { integerType, ORG_TYPE } from '../validation/scalar-types.mjs';
import { composeDefinitionCall } from './composed-call.mjs';
import { definitionAfterRun } from './definition-record.mjs';
import { runView } from './run-record.mjs';
import { dueOccurrences, firstOccurrenceAfter } from './schedule-occurrences.mjs';

/** `reports.run_due` (doc §6.4). */

export const RUN_DUE_SPECS = Object.freeze([
  requiredField('org', ORG_TYPE),
  optionalField('max_runs', integerType(1, 50), 50),
]);

/** Definitions due at `at`, by next_run then definition_id ascending. */
export function dueDefinitions(definitions, at) {
  return definitions
    .filter((record) => record.schedule !== null && record.schedule.next_run <= at)
    .sort(
      (a, b) =>
        compareCodePoints(a.schedule.next_run, b.schedule.next_run) || compareCodePoints(a.definition_id, b.definition_id),
    );
}

/**
 * Runs the report of a definition in JSON without paging; a failure of the
 * report is an outcome, not an error of run_due.
 * @returns {{ error: string | null, row_count: number | null }}
 */
export function attemptScheduledReport(definition, org, at, sources) {
  const { descriptor, call } = composeDefinitionCall(definition, { org, format: 'json', limit: null, cursor: null });
  try {
    return { error: null, row_count: executeReportCall(descriptor, call, at, sources).row_count };
  } catch (error) {
    if (error instanceof ReportsError) return { error: error.code, row_count: null };
    throw error;
  }
}

/**
 * Processes one due definition: execution, record, statistics, next_run.
 * @returns {object} the run view plus `skipped`
 */
export function processDueDefinition(repository, sources, org, definition, at) {
  const occurrences = dueOccurrences(definition.schedule, definition.schedule.next_run, at);
  const outcome = attemptScheduledReport(definition, org, at, sources);
  const run = repository.appendRun(org, definition, { trigger: 'schedule', scheduled_for: occurrences.latest, at, ...outcome });
  const schedule = { ...definition.schedule, next_run: firstOccurrenceAfter(definition.schedule, at) };
  repository.putDefinition(org, { ...definitionAfterRun(definition, at), schedule });
  return { ...runView(run), skipped: occurrences.count - 1 };
}

/** Smallest next_run among the scheduled definitions, or null. */
export function earliestNextRun(definitions) {
  const nextRuns = definitions.filter((record) => record.schedule !== null).map((record) => record.schedule.next_run);
  return nextRuns.length === 0 ? null : nextRuns.sort(compareCodePoints)[0];
}

/** @returns {{ ok: true, runs: object[], next_due: string | null }} */
export function runDue(repository, openSources, args, at) {
  const { values } = validateObject(args, RUN_DUE_SPECS);
  const due = dueDefinitions(repository.definitions(values.org), at).slice(0, values.max_runs);
  const sources = due.length === 0 ? null : openSources();
  const runs = due.map((definition) => processDueDefinition(repository, sources, values.org, definition, at));
  return { ok: true, runs, next_due: earliestNextRun(repository.definitions(values.org)) };
}
