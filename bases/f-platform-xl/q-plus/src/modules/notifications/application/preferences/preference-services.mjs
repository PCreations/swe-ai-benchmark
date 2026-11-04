import { failedPrecondition } from '../../errors/notification-error.mjs';
import { requireShape } from '../../validation/argument-shape.mjs';
import { SET_PREFERENCES_SHAPE, GET_PREFERENCES_SHAPE } from '../../validation/schemas/preference-schemas.mjs';
import { applyPreferenceUpdate } from '../../domain/preferences/preference-update.mjs';
import { respectsSecurityInvariants } from '../../domain/preferences/security-invariants.mjs';
import { success } from '../../format/envelopes.mjs';
import { toPreferenceView } from '../../format/preference-view.mjs';
import { persistOrg } from '../service-context.mjs';

/**
 * Preference operations (§7.6, §7.7).
 */

/**
 * `notifications.set_preferences`. Controls: INVALID_ARGUMENT,
 * FAILED_PRECONDITION (security invariants of the result).
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function setPreferences(context, rawArgs) {
  const args = requireShape(rawArgs, SET_PREFERENCES_SHAPE);
  const state = context.repository.load(args.org);
  const next = applyPreferenceUpdate(state.preferencesOf(args.recipient), args);
  if (!respectsSecurityInvariants(next)) throw failedPrecondition('security requires immediate email');
  state.preferences.set(args.recipient, next);
  persistOrg(context, args.org, state);
  return success(toPreferenceView(next));
}

/**
 * `notifications.get_preferences`: an unknown recipient gets the defaults
 * with `customized: false`.
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function getPreferences(context, rawArgs) {
  const args = requireShape(rawArgs, GET_PREFERENCES_SHAPE);
  const state = context.repository.load(args.org);
  return success(toPreferenceView(state.preferencesOf(args.recipient)));
}
