import { assertShape } from '../../validation/shape-validator.mjs';
import { RESOLVE_SCHEMA } from '../../validation/schemas/override-schemas.mjs';
import { resolveSetting } from '../../domain/definitions/resolver.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toResolutionView } from '../../format/override-views.mjs';
import { requireDefinition } from '../lookups.mjs';

/**
 * `settings.resolve` (§7.8): effective value of one setting and its
 * source. Controls: INVALID_ARGUMENT, NOT_FOUND. No effect.
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function resolveOneSetting(context, rawArgs) {
  const args = assertShape(rawArgs, RESOLVE_SCHEMA);
  const state = context.repository.load(args.org);
  const definition = requireDefinition(state, args.key);
  const resolution = resolveSetting(definition, state.overridesOf(args.key), {
    site: args.site,
    user: args.user,
  });
  return okResponse(toResolutionView(definition, resolution));
}
