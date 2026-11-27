import { assertShape } from '../../validation/shape-validator.mjs';
import { LIST_DEFINITIONS_SCHEMA } from '../../validation/schemas/definition-schemas.mjs';
import { compareCodePoints, startsWithPrefix } from '../../shared/unicode-text.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toDefinitionView } from '../../format/definition-view.mjs';
import { paginateByKey } from '../keyset-pagination.mjs';

/**
 * `settings.list_definitions` (§7.4): definitions whose key starts with
 * `prefix`, strictly after `cursor`, sorted by key, one page at a time.
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function listDefinitions(context, rawArgs) {
  const args = assertShape(rawArgs, LIST_DEFINITIONS_SCHEMA);
  const state = context.repository.load(args.org);
  const candidates = [...state.definitions.values()]
    .filter((definition) => startsWithPrefix(definition.key, args.prefix ?? ''))
    .filter((definition) => isAfterCursor(definition.key, args.cursor))
    .sort((left, right) => compareCodePoints(left.key, right.key));
  const { page, nextCursor } = paginateByKey(candidates, args.limit, (definition) => definition.key);
  return okResponse({ items: page.map(toDefinitionView), next_cursor: nextCursor });
}

/**
 * @param {string} key
 * @param {string|undefined} cursor
 * @returns {boolean}
 */
function isAfterCursor(key, cursor) {
  return cursor === undefined || compareCodePoints(key, cursor) > 0;
}
