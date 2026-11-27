import { FIELD } from '../field-rules.mjs';

/**
 * Argument schemas of the operations on setting definitions (§7.1 to §7.4).
 */

/** `settings.define` */
export const DEFINE_SCHEMA = Object.freeze({
  org: FIELD.org,
  key: FIELD.key,
  type: FIELD.type,
  default: FIELD.value,
  constraints: FIELD.optionalConstraints,
  scopes: FIELD.optionalScopes,
  description: FIELD.optionalDescription,
  actor: FIELD.actor,
});

/** `settings.redefine` */
export const REDEFINE_SCHEMA = Object.freeze({
  org: FIELD.org,
  key: FIELD.key,
  type: FIELD.type,
  default: FIELD.optionalRawValue,
  constraints: FIELD.optionalConstraints,
  scopes: FIELD.optionalScopes,
  description: FIELD.optionalDescription,
  actor: FIELD.actor,
  expected_revision: FIELD.optionalRevision,
});

/** `settings.get_definition` */
export const GET_DEFINITION_SCHEMA = Object.freeze({
  org: FIELD.org,
  key: FIELD.key,
});

/** `settings.list_definitions` */
export const LIST_DEFINITIONS_SCHEMA = Object.freeze({
  org: FIELD.org,
  prefix: FIELD.optionalPrefix,
  cursor: FIELD.optionalKey,
  limit: FIELD.optionalLimit,
});
