import { compareCodePoints } from '../shared/ordering.mjs';
import { optionalField, requiredField } from '../validation/field-schema.mjs';
import { validateObject } from '../validation/object-validator.mjs';
import { BOOLEAN_TYPE, DEFINITION_ID_TYPE, LIMIT_TYPE, ORG_TYPE } from '../validation/scalar-types.mjs';
import { definitionView } from './definition-record.mjs';
import { REPORT_NAME_TYPE } from './definition-arguments.mjs';

/** `reports.list_definitions` (doc §6.2). */

export const LIST_DEFINITIONS_SPECS = Object.freeze([
  requiredField('org', ORG_TYPE),
  optionalField('report', REPORT_NAME_TYPE),
  optionalField('scheduled', BOOLEAN_TYPE),
  optionalField('limit', LIMIT_TYPE, 20),
  optionalField('cursor', DEFINITION_ID_TYPE),
]);

/**
 * True when a definition passes the cursor and the filters.
 * @param {object} filters validated arguments
 */
export function isListedDefinition(record, filters) {
  if (filters.cursor !== null && compareCodePoints(record.definition_id, filters.cursor) <= 0) return false;
  if (filters.report !== null && record.report !== filters.report) return false;
  return filters.scheduled === null || (record.schedule !== null) === filters.scheduled;
}

/** @returns {{ ok: true, definitions: object[], next_cursor: string | null }} */
export function listDefinitions(repository, args) {
  const { values } = validateObject(args, LIST_DEFINITIONS_SPECS);
  const retained = repository.definitions(values.org).filter((record) => isListedDefinition(record, values));
  const page = retained.slice(0, values.limit);
  const nextCursor = retained.length > page.length ? page[page.length - 1].definition_id : null;
  return { ok: true, definitions: page.map(definitionView), next_cursor: nextCursor };
}
