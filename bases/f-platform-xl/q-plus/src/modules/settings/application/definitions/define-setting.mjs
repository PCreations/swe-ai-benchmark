import { alreadyExists, resourceExhausted } from '../../errors/settings-error.mjs';
import { assertShape } from '../../validation/shape-validator.mjs';
import { DEFINE_SCHEMA } from '../../validation/schemas/definition-schemas.mjs';
import { SCOPE_ORDER, canonicalScopes } from '../../domain/scopes.mjs';
import { createDefinition, summarizeDefinition } from '../../domain/definitions/definition.mjs';
import { emptyOverrideSlots } from '../../domain/definitions/override-slots.mjs';
import { settingHistoryDraft } from '../../domain/history/history-entry.mjs';
import { HISTORY_ACTIONS } from '../../domain/history/history-vocabulary.mjs';
import { MAX_DEFINITIONS_PER_ORG } from '../../domain/limits.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toDefinitionView } from '../../format/definition-view.mjs';
import { commitOrg } from '../settings-context.mjs';
import { constraintsArgument, defaultArgument, descriptionArgument } from './definition-arguments.mjs';

/**
 * `settings.define` (§7.1): creates a definition at revision 1.
 *
 * Controls: INVALID_ARGUMENT (shape, constraints, default), ALREADY_EXISTS,
 * RESOURCE_EXHAUSTED.
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function defineSetting(context, rawArgs, request) {
  const args = assertShape(rawArgs, DEFINE_SCHEMA);
  const constraints = constraintsArgument(args.type, args.constraints);
  const defaultValue = defaultArgument(args.type, args.default, constraints);
  const state = context.repository.load(args.org);
  assertDefinable(state, args.key);
  const definition = createDefinition({
    key: args.key,
    type: args.type,
    description: descriptionArgument(args.description) ?? '',
    defaultValue,
    constraints,
    scopes: canonicalScopes(args.scopes ?? SCOPE_ORDER),
    at: request.at,
  });
  state.saveDefinition(definition, emptyOverrideSlots());
  state.record(defineDraft(definition, args.actor, request.at));
  commitOrg(context, args.org, state);
  return okResponse(toDefinitionView(definition));
}

/**
 * @param {OrgSettings} state
 * @param {string} key
 */
function assertDefinable(state, key) {
  if (state.findDefinition(key) !== undefined) throw alreadyExists(`setting ${key} exists`);
  if (state.definitions.size >= MAX_DEFINITIONS_PER_ORG) throw resourceExhausted('too many settings');
}

/**
 * @param {Definition} definition
 * @param {string} actor
 * @param {string} at
 */
function defineDraft(definition, actor, at) {
  return settingHistoryDraft({
    at,
    key: definition.key,
    action: HISTORY_ACTIONS.DEFINE,
    actor,
    revision: definition.revision,
    oldValue: null,
    newValue: summarizeDefinition(definition),
  });
}
