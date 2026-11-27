import { alreadyExists, resourceExhausted } from '../../errors/settings-error.mjs';
import { assertShape } from '../../validation/shape-validator.mjs';
import { DEFINE_FLAG_SCHEMA } from '../../validation/schemas/flag-schemas.mjs';
import { createFlag, summarizeFlag } from '../../domain/flags/flag.mjs';
import { flagHistoryDraft } from '../../domain/history/history-entry.mjs';
import { HISTORY_ACTIONS } from '../../domain/history/history-vocabulary.mjs';
import { MAX_FLAGS_PER_ORG } from '../../domain/limits.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toFlagView } from '../../format/flag-view.mjs';
import { commitOrg } from '../settings-context.mjs';
import { flagChangesFrom, assertProvidedListsDisjoint } from './flag-arguments.mjs';

/**
 * `settings.define_flag` (§7.11): creates a flag at version 1.
 * Controls: INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED.
 *
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function defineFlag(context, rawArgs, request) {
  const args = assertShape(rawArgs, DEFINE_FLAG_SCHEMA);
  const changes = flagChangesFrom(args);
  assertProvidedListsDisjoint({ allow: changes.allow ?? [], deny: changes.deny ?? [] });
  const state = context.repository.load(args.org);
  if (state.findFlag(args.flag) !== undefined) throw alreadyExists(`flag ${args.flag} exists`);
  if (state.flags.size >= MAX_FLAGS_PER_ORG) throw resourceExhausted('too many flags');
  const flag = createFlag({ ...changes, flag: args.flag, salt: args.salt, at: request.at });
  state.saveFlag(flag);
  state.record(flagHistoryDraft({
    at: request.at,
    key: flag.flag,
    action: HISTORY_ACTIONS.FLAG_DEFINE,
    actor: args.actor,
    revision: flag.version,
    oldValue: null,
    newValue: summarizeFlag(flag),
  }));
  commitOrg(context, args.org, state);
  return okResponse(toFlagView(flag));
}
