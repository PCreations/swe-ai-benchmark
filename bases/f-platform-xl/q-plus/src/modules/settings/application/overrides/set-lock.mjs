import { assertShape } from '../../validation/shape-validator.mjs';
import { SET_LOCK_SCHEMA } from '../../validation/schemas/override-schemas.mjs';
import { nextRevision, withLockState } from '../../domain/definitions/definition.mjs';
import { settingHistoryDraft } from '../../domain/history/history-entry.mjs';
import { lockActionFor } from '../../domain/history/history-vocabulary.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toLockView } from '../../format/override-views.mjs';
import { commitOrg } from '../settings-context.mjs';
import { requireDefinition } from '../lookups.mjs';
import { assertExpectedRevision } from '../optimistic-lock.mjs';

/**
 * `settings.set_lock` (§7.7): poses or removes the lock of a setting.
 * Controls: INVALID_ARGUMENT, NOT_FOUND, CONFLICT.
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function setLock(context, rawArgs, request) {
  const args = assertShape(rawArgs, SET_LOCK_SCHEMA);
  const state = context.repository.load(args.org);
  const definition = requireDefinition(state, args.key);
  assertExpectedRevision(args.expected_revision, definition.revision);
  if (definition.locked === args.locked) return okResponse(toLockView(definition, false));
  const next = nextRevision(withLockState(definition, args.locked), request.at);
  state.saveDefinition(next);
  state.record(settingHistoryDraft({
    at: request.at,
    key: next.key,
    action: lockActionFor(args.locked),
    actor: args.actor,
    revision: next.revision,
    oldValue: definition.locked,
    newValue: next.locked,
  }));
  commitOrg(context, args.org, state);
  return okResponse(toLockView(next, true));
}
