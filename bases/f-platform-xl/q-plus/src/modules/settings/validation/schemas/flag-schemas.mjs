import { FIELD } from '../field-rules.mjs';

/**
 * Argument schemas of the feature flag operations (§7.11 to §7.15).
 */

/** `settings.define_flag` */
export const DEFINE_FLAG_SCHEMA = Object.freeze({
  org: FIELD.org,
  flag: FIELD.flag,
  actor: FIELD.actor,
  description: FIELD.optionalDescription,
  enabled: FIELD.optionalBoolean,
  rollout_bp: FIELD.optionalRollout,
  allow: FIELD.optionalIdList,
  deny: FIELD.optionalIdList,
  sites: FIELD.optionalIdList,
  salt: FIELD.optionalIdentifier,
});

/** `settings.update_flag` */
export const UPDATE_FLAG_SCHEMA = Object.freeze({
  org: FIELD.org,
  flag: FIELD.flag,
  actor: FIELD.actor,
  description: FIELD.optionalDescription,
  enabled: FIELD.optionalBoolean,
  rollout_bp: FIELD.optionalRollout,
  allow: FIELD.optionalIdList,
  deny: FIELD.optionalIdList,
  sites: FIELD.optionalIdList,
  expected_version: FIELD.optionalRevision,
});

/** `settings.get_flag` */
export const GET_FLAG_SCHEMA = Object.freeze({
  org: FIELD.org,
  flag: FIELD.flag,
});

/** `settings.list_flags` */
export const LIST_FLAGS_SCHEMA = Object.freeze({
  org: FIELD.org,
  prefix: FIELD.optionalPrefix,
});

/** `settings.evaluate_flag` */
export const EVALUATE_FLAG_SCHEMA = Object.freeze({
  org: FIELD.org,
  flag: FIELD.flag,
  subject: FIELD.subject,
  site: FIELD.optionalIdentifier,
});
