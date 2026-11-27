import { FIELD } from '../field-rules.mjs';

/**
 * Argument schemas of the operations on overrides, locks and resolution
 * (§7.5 to §7.9).
 */

/** `settings.set` */
export const SET_SCHEMA = Object.freeze({
  org: FIELD.org,
  key: FIELD.key,
  scope: FIELD.scope,
  scope_id: FIELD.optionalScopeId,
  value: FIELD.value,
  actor: FIELD.actor,
  expected_revision: FIELD.optionalRevision,
});

/** `settings.unset` */
export const UNSET_SCHEMA = Object.freeze({
  org: FIELD.org,
  key: FIELD.key,
  scope: FIELD.scope,
  scope_id: FIELD.optionalScopeId,
  actor: FIELD.actor,
  expected_revision: FIELD.optionalRevision,
});

/** `settings.set_lock` */
export const SET_LOCK_SCHEMA = Object.freeze({
  org: FIELD.org,
  key: FIELD.key,
  locked: FIELD.requiredBoolean,
  actor: FIELD.actor,
  expected_revision: FIELD.optionalRevision,
});

/** `settings.resolve` */
export const RESOLVE_SCHEMA = Object.freeze({
  org: FIELD.org,
  key: FIELD.key,
  site: FIELD.optionalIdentifier,
  user: FIELD.optionalIdentifier,
});

/** `settings.resolve_all` */
export const RESOLVE_ALL_SCHEMA = Object.freeze({
  org: FIELD.org,
  site: FIELD.optionalIdentifier,
  user: FIELD.optionalIdentifier,
  prefix: FIELD.optionalPrefix,
});
