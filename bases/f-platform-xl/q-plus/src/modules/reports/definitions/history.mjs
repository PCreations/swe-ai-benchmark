import { failNotFound } from '../shared/reports-error.mjs';
import { optionalField, requiredField } from '../validation/field-schema.mjs';
import { validateObject } from '../validation/object-validator.mjs';
import { DEFINITION_ID_TYPE, enumType, LIMIT_TYPE, ORG_TYPE, RUN_CURSOR_TYPE } from '../validation/scalar-types.mjs';
import { runNumberOf, runView } from './run-record.mjs';

/** `reports.history` (doc §6.5). */

export const HISTORY_SPECS = Object.freeze([
  requiredField('org', ORG_TYPE),
  optionalField('definition_id', DEFINITION_ID_TYPE),
  optionalField('trigger', enumType(['manual', 'schedule'])),
  optionalField('status', enumType(['ok', 'error'])),
  optionalField('limit', LIMIT_TYPE, 20),
  optionalField('cursor', RUN_CURSOR_TYPE),
]);

/**
 * True when a run passes the filters and lies strictly before the cursor.
 * @param {object} filters validated arguments
 */
export function isListedRun(run, filters) {
  if (filters.cursor !== null && runNumberOf(run.run_id) >= runNumberOf(filters.cursor)) return false;
  if (filters.definition_id !== null && run.definition_id !== filters.definition_id) return false;
  if (filters.trigger !== null && run.trigger !== filters.trigger) return false;
  return filters.status === null || run.status === filters.status;
}

/** @returns {{ ok: true, runs: object[], next_cursor: string | null }} */
export function listHistory(repository, args) {
  const { values } = validateObject(args, HISTORY_SPECS);
  if (values.definition_id !== null && repository.definition(values.org, values.definition_id) === null) failNotFound();
  const retained = repository.runs(values.org).filter((run) => isListedRun(run, values)).reverse();
  const page = retained.slice(0, values.limit);
  const nextCursor = retained.length > page.length ? page[page.length - 1].run_id : null;
  return { ok: true, runs: page.map(runView), next_cursor: nextCursor };
}
