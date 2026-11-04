import { assertShape } from '../../validation/shape-validator.mjs';
import { RESOLVE_ALL_SCHEMA } from '../../validation/schemas/override-schemas.mjs';
import { compareCodePoints, startsWithPrefix } from '../../shared/unicode-text.mjs';
import { resolveSetting } from '../../domain/definitions/resolver.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toResolvedValueItem } from '../../format/override-views.mjs';

/**
 * `settings.resolve_all` (§7.9): effective values of every setting whose
 * key starts with `prefix`, sorted by key, without pagination.
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function resolveAllSettings(context, rawArgs) {
  const args = assertShape(rawArgs, RESOLVE_ALL_SCHEMA);
  const state = context.repository.load(args.org);
  const target = { site: args.site, user: args.user };
  const values = [...state.definitions.values()]
    .filter((definition) => startsWithPrefix(definition.key, args.prefix ?? ''))
    .sort((left, right) => compareCodePoints(left.key, right.key))
    .map((definition) => toResolvedValueItem(
      definition,
      resolveSetting(definition, state.overridesOf(definition.key), target),
    ));
  return okResponse({ site: args.site ?? null, user: args.user ?? null, values });
}
