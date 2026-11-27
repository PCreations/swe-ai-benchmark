import { assertShape } from '../../validation/shape-validator.mjs';
import {
  GET_FLAG_SCHEMA, LIST_FLAGS_SCHEMA, EVALUATE_FLAG_SCHEMA,
} from '../../validation/schemas/flag-schemas.mjs';
import { compareCodePoints, startsWithPrefix } from '../../shared/unicode-text.mjs';
import { evaluateFlagRules } from '../../domain/flags/flag-evaluator.mjs';
import { okResponse } from '../../format/responses.mjs';
import { toFlagView, toFlagEvaluationView } from '../../format/flag-view.mjs';
import { requireFlag } from '../lookups.mjs';

/**
 * Read-only flag operations (§7.13 to §7.15). None of them has an effect.
 */

/**
 * `settings.get_flag`. Controls: INVALID_ARGUMENT, NOT_FOUND.
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function getFlag(context, rawArgs) {
  const args = assertShape(rawArgs, GET_FLAG_SCHEMA);
  const state = context.repository.load(args.org);
  return okResponse(toFlagView(requireFlag(state, args.flag)));
}

/**
 * `settings.list_flags`: flags whose name starts with `prefix`, sorted.
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function listFlags(context, rawArgs) {
  const args = assertShape(rawArgs, LIST_FLAGS_SCHEMA);
  const state = context.repository.load(args.org);
  const items = [...state.flags.values()]
    .filter((flag) => startsWithPrefix(flag.flag, args.prefix ?? ''))
    .sort((left, right) => compareCodePoints(left.flag, right.flag))
    .map(toFlagView);
  return okResponse({ items });
}

/**
 * `settings.evaluate_flag`. Controls: INVALID_ARGUMENT, NOT_FOUND.
 * @param {SettingsContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function evaluateFlag(context, rawArgs) {
  const args = assertShape(rawArgs, EVALUATE_FLAG_SCHEMA);
  const state = context.repository.load(args.org);
  const flag = requireFlag(state, args.flag);
  const decision = evaluateFlagRules(flag, args.subject, args.site);
  return okResponse(toFlagEvaluationView(flag, args.subject, decision));
}
