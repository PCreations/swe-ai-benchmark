import { assertShape } from '../../validation/shape-validator.mjs';
import { GET_DEFINITION_SCHEMA } from '../../validation/schemas/definition-schemas.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toDefinitionView } from '../../format/definition-view.mjs';
import { requireDefinition } from '../lookups.mjs';

/**
 * `settings.get_definition` (§7.3). Controls: INVALID_ARGUMENT, NOT_FOUND.
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function getDefinition(context, rawArgs) {
  const args = assertShape(rawArgs, GET_DEFINITION_SCHEMA);
  const state = context.repository.load(args.org);
  return okResponse(toDefinitionView(requireDefinition(state, args.key)));
}
