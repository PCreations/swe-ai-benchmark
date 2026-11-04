import { failedPrecondition } from '../../errors/settings-error.mjs';
import { assertShape } from '../../validation/shape-validator.mjs';
import { REDEFINE_SCHEMA } from '../../validation/schemas/definition-schemas.mjs';
import {
  definitionChanged, nextRevision, summarizeDefinition,
} from '../../domain/definitions/definition.mjs';
import { applyRedefinition } from '../../domain/definitions/redefinition.mjs';
import { definitionIsCoherent } from '../../domain/definitions/coherence.mjs';
import { settingHistoryDraft } from '../../domain/history/history-entry.mjs';
import { HISTORY_ACTIONS } from '../../domain/history/history-vocabulary.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toDefinitionView } from '../../format/definition-view.mjs';
import { commitOrg } from '../settings-context.mjs';
import { requireDefinition } from '../lookups.mjs';
import { assertExpectedRevision } from '../optimistic-lock.mjs';
import { constraintsArgument, defaultArgument, descriptionArgument } from './definition-arguments.mjs';

/**
 * `settings.redefine` (§7.2): replaces the provided fields of a definition.
 *
 * Controls: INVALID_ARGUMENT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION
 * (type differs), FAILED_PRECONDITION (incoherent result).
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function redefineSetting(context, rawArgs, request) {
  const args = assertShape(rawArgs, REDEFINE_SCHEMA);
  const changes = redefinitionChanges(args);
  const state = context.repository.load(args.org);
  const current = requireDefinition(state, args.key);
  assertExpectedRevision(args.expected_revision, current.revision);
  if (current.type !== args.type) throw failedPrecondition('the type of a setting is immutable');
  const candidate = applyRedefinition(current, changes);
  const slots = state.overridesOf(args.key);
  if (!definitionIsCoherent(candidate, slots)) throw failedPrecondition('incoherent definition');
  if (!definitionChanged(current, candidate)) {
    return okResponse({ ...toDefinitionView(current), changed: false });
  }
  const next = nextRevision(candidate, request.at);
  state.saveDefinition(next);
  state.record(redefineDraft(current, next, args.actor, request.at));
  commitOrg(context, args.org, state);
  return okResponse({ ...toDefinitionView(next), changed: true });
}

/**
 * Normalised changes carried by the arguments (control 1).
 * @param {Record<string, any>} args
 * @returns {RedefinitionChanges}
 */
function redefinitionChanges(args) {
  const constraints = args.constraints === undefined
    ? undefined
    : constraintsArgument(args.type, args.constraints);
  const defaultValue = args.default === undefined
    ? undefined
    : defaultArgument(args.type, args.default, constraints);
  return {
    defaultValue,
    constraints,
    scopes: args.scopes,
    description: descriptionArgument(args.description),
  };
}

/**
 * @param {Definition} before
 * @param {Definition} after
 * @param {string} actor
 * @param {string} at
 */
function redefineDraft(before, after, actor, at) {
  return settingHistoryDraft({
    at,
    key: after.key,
    action: HISTORY_ACTIONS.REDEFINE,
    actor,
    revision: after.revision,
    oldValue: summarizeDefinition(before),
    newValue: summarizeDefinition(after),
  });
}
