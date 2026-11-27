import { invalidArgument } from '../errors/settings-error.mjs';
import { ORG_SCOPE } from '../domain/scopes.mjs';

/**
 * Presence rule of `scope_id` (§4.1): required for `site` and `user`,
 * forbidden for `org`. Part of the shape check of `set` and `unset`.
 */

/**
 * Throws `INVALID_ARGUMENT` when `scope_id` does not match the scope.
 * @param {{ scope: string, scope_id?: string }} args
 */
export function assertScopeTarget(args) {
  const hasScopeId = Object.hasOwn(args, 'scope_id');
  if (args.scope === ORG_SCOPE && hasScopeId) {
    throw invalidArgument('scope_id is forbidden at org level');
  }
  if (args.scope !== ORG_SCOPE && !hasScopeId) {
    throw invalidArgument('scope_id is required at site and user level');
  }
}

/**
 * Returns the `scope_id` used in responses and history (`null` for org).
 * @param {{ scope: string, scope_id?: string }} args
 * @returns {string|null}
 */
export function scopeIdOf(args) {
  return args.scope === ORG_SCOPE ? null : args.scope_id;
}
