/**
 * Argument schemas of retention, purge, legal holds and stats (§6.9 to §6.13).
 */
import { auditOrgRule, holdIdRule, nullableRule, targetIdRule, targetTypeRule, wholeNumberRule } from '../field-rules.mjs';
import { reasonRule } from '../reason-text.mjs';

/** Longest retention, in days. */
export const MAX_RETENTION_DAYS = 3650;

/** `audit.set_retention`: `days` is required and may be `null`. */
export const SET_RETENTION_SCHEMA = Object.freeze({
  required: { org: auditOrgRule, days: nullableRule(wholeNumberRule(1, MAX_RETENTION_DAYS, 'days')) },
});

/** `audit.purge`, `audit.stats`. */
export const ORG_ONLY_SCHEMA = Object.freeze({
  required: { org: auditOrgRule },
});

/** `audit.place_hold`. */
export const PLACE_HOLD_SCHEMA = Object.freeze({
  required: { org: auditOrgRule, hold_id: holdIdRule, target_type: targetTypeRule },
  optional: { target_id: targetIdRule, reason: reasonRule },
  defaults: { reason: '' },
});

/** `audit.release_hold`. */
export const RELEASE_HOLD_SCHEMA = Object.freeze({
  required: { org: auditOrgRule, hold_id: holdIdRule },
});
