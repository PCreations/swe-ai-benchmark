import { assertShape } from '../../validation/shape-validator.mjs';
import { SET_SCHEMA } from '../../validation/schemas/override-schemas.mjs';
import { assertScopeTarget, scopeIdOf } from '../../validation/scope-target.mjs';
import { jsonEquals } from '../../shared/json-value.mjs';
import { nextRevision } from '../../domain/definitions/definition.mjs';
import { readOverride, writeOverride } from '../../domain/definitions/override-slots.mjs';
import { settingHistoryDraft } from '../../domain/history/history-entry.mjs';
import { HISTORY_ACTIONS } from '../../domain/history/history-vocabulary.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toSetView } from '../../format/override-views.mjs';
import { commitOrg } from '../settings-context.mjs';
import { requireDefinition } from '../lookups.mjs';
import { assertExpectedRevision } from '../optimistic-lock.mjs';
import { assertScopeWritable, acceptedOverrideValue } from './override-guards.mjs';

/**
 * `settings.set` (§7.5): poses an override at one level.
 *
 * Controls: INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION (scope),
 * FAILED_PRECONDITION (lock), CONFLICT, FAILED_PRECONDITION (type),
 * OUT_OF_RANGE.
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function setOverride(context, rawArgs, request) {
  const args = assertShape(rawArgs, SET_SCHEMA);
  assertScopeTarget(args);
  const state = context.repository.load(args.org);
  const definition = requireDefinition(state, args.key);
  assertScopeWritable(definition, args.scope);
  assertExpectedRevision(args.expected_revision, definition.revision);
  const value = acceptedOverrideValue(definition, args.value);
  const scopeId = scopeIdOf(args);
  const slots = state.overridesOf(args.key);
  const previous = readOverride(slots, args.scope, scopeId);
  const outcome = { scope: args.scope, scopeId, value, changed: false };
  if (previous !== undefined && jsonEquals(previous, value)) {
    return okResponse(toSetView(definition, outcome));
  }
  const next = nextRevision(definition, request.at);
  state.saveDefinition(next, writeOverride(slots, args.scope, scopeId, value));
  state.record(setDraft({ ...outcome, previous }, next, args.actor, request.at));
  commitOrg(context, args.org, state);
  return okResponse(toSetView(next, { ...outcome, changed: true }));
}

/**
 * @param {{ scope: string, scopeId: string|null, value: unknown, previous: unknown }} change
 * @param {Definition} definition
 * @param {string} actor
 * @param {string} at
 */
function setDraft(change, definition, actor, at) {
  return settingHistoryDraft({
    at,
    key: definition.key,
    action: HISTORY_ACTIONS.SET,
    scope: change.scope,
    scopeId: change.scopeId,
    actor,
    revision: definition.revision,
    oldValue: change.previous ?? null,
    newValue: change.value,
  });
}
