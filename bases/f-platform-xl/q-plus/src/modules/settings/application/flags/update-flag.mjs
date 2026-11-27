import { failedPrecondition } from '../../errors/settings-error.mjs';
import { assertShape } from '../../validation/shape-validator.mjs';
import { UPDATE_FLAG_SCHEMA } from '../../validation/schemas/flag-schemas.mjs';
import {
  applyFlagChanges, flagChanged, listsAreDisjoint, nextFlagVersion, summarizeFlag,
} from '../../domain/flags/flag.mjs';
import { flagHistoryDraft } from '../../domain/history/history-entry.mjs';
import { HISTORY_ACTIONS } from '../../domain/history/history-vocabulary.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toFlagView } from '../../format/flag-view.mjs';
import { commitOrg } from '../settings-context.mjs';
import { requireFlag } from '../lookups.mjs';
import { assertExpectedRevision } from '../optimistic-lock.mjs';
import { flagChangesFrom, assertProvidedListsDisjoint } from './flag-arguments.mjs';

/**
 * `settings.update_flag` (§7.12): replaces the provided fields of a flag;
 * the salt never changes.
 *
 * Controls: INVALID_ARGUMENT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION
 * (resulting lists not disjoint).
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function updateFlag(context, rawArgs, request) {
  const args = assertShape(rawArgs, UPDATE_FLAG_SCHEMA);
  const changes = flagChangesFrom(args);
  assertProvidedListsDisjoint(changes);
  const state = context.repository.load(args.org);
  const current = requireFlag(state, args.flag);
  assertExpectedRevision(args.expected_version, current.version);
  const candidate = applyFlagChanges(current, changes);
  if (!listsAreDisjoint(candidate.allow, candidate.deny)) {
    throw failedPrecondition('a subject cannot be both allowed and denied');
  }
  if (!flagChanged(current, candidate)) return okResponse({ ...toFlagView(current), changed: false });
  const next = nextFlagVersion(candidate, request.at);
  state.saveFlag(next);
  state.record(flagHistoryDraft({
    at: request.at,
    key: next.flag,
    action: HISTORY_ACTIONS.FLAG_UPDATE,
    actor: args.actor,
    revision: next.version,
    oldValue: summarizeFlag(current),
    newValue: summarizeFlag(next),
  }));
  commitOrg(context, args.org, state);
  return okResponse({ ...toFlagView(next), changed: true });
}
