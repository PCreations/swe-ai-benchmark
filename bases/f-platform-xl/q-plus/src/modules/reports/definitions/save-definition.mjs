import { failAlreadyExists, failNotFound, failResourceExhausted } from '../shared/reports-error.mjs';
import { createDefinitionRecord, definitionView, replaceDefinitionRecord } from './definition-record.mjs';
import { validateSaveDefinition } from './definition-arguments.mjs';

/** `reports.save_definition` (doc §6.1). */

/** Most definitions an organization may hold. */
export const MAX_DEFINITIONS_PER_ORG = 50;

/** Steps 2 to 4: existence against `replace`, then the quota on creation. */
export function checkDefinitionSlot(repository, org, existing, replace) {
  if (existing !== null && !replace) failAlreadyExists();
  if (existing === null && replace) failNotFound();
  if (existing === null && repository.definitionCount(org) >= MAX_DEFINITIONS_PER_ORG) failResourceExhausted();
}

/** @returns {{ ok: true, definition: object }} */
export function saveDefinition(repository, args, at) {
  const { org, replace, input } = validateSaveDefinition(args);
  const existing = repository.definition(org, input.definition_id);
  checkDefinitionSlot(repository, org, existing, replace);
  const record = existing === null ? createDefinitionRecord(input, at) : replaceDefinitionRecord(existing, input, at);
  repository.putDefinition(org, record);
  return { ok: true, definition: definitionView(record) };
}
