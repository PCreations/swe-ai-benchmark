import { notFound } from '../../errors/settings-error.mjs';
import { assertShape } from '../../validation/shape-validator.mjs';
import { UNSET_SCHEMA } from '../../validation/schemas/override-schemas.mjs';
import { assertScopeTarget, scopeIdOf } from '../../validation/scope-target.mjs';
import { nextRevision } from '../../domain/definitions/definition.mjs';
import { readOverride, writeOverride } from '../../domain/definitions/override-slots.mjs';
import { settingHistoryDraft } from '../../domain/history/history-entry.mjs';
import { HISTORY_ACTIONS } from '../../domain/history/history-vocabulary.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toUnsetView } from '../../format/override-views.mjs';
import { commitOrg } from '../settings-context.mjs';
import { requireDefinition } from '../lookups.mjs';
import { assertExpectedRevision } from '../optimistic-lock.mjs';

/**
 * `settings.unset` (§7.6): removes an override. Neither the lock nor the
 * allowed scopes are checked, so that stale overrides can be cleaned up.
 *
 * Controls: INVALID_ARGUMENT, NOT_FOUND (key), CONFLICT, NOT_FOUND
 * (override).
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function unsetOverride(context, rawArgs, request) {
  const args = assertShape(rawArgs, UNSET_SCHEMA);
  assertScopeTarget(args);
  const state = context.repository.load(args.org);
  const definition = requireDefinition(state, args.key);
  assertExpectedRevision(args.expected_revision, definition.revision);
  const scopeId = scopeIdOf(args);
  const slots = state.overridesOf(args.key);
  const removed = readOverride(slots, args.scope, scopeId);
  if (removed === undefined) throw notFound('no override at this level');
  const next = nextRevision(definition, request.at);
  state.saveDefinition(next, writeOverride(slots, args.scope, scopeId, undefined));
  state.record(settingHistoryDraft({
    at: request.at,
    key: next.key,
    action: HISTORY_ACTIONS.UNSET,
    scope: args.scope,
    scopeId,
    actor: args.actor,
    revision: next.revision,
    oldValue: removed,
    newValue: null,
  }));
  commitOrg(context, args.org, state);
  return okResponse(toUnsetView(next, args.scope, scopeId));
}
