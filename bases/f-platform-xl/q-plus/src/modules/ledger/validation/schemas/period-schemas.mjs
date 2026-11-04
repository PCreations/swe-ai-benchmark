/**
 * Argument schemas of the period lock operations (§4.11, §4.12) and of `status` (§4.16).
 */
import { orgRule, periodRule } from '../rules.mjs';

/** `ledger.close_period` and `ledger.reopen_period`. */
export const PERIOD_SCHEMA = Object.freeze({
  required: { org: orgRule, period: periodRule },
});

/** `ledger.status`. */
export const STATUS_SCHEMA = Object.freeze({
  required: { org: orgRule },
});
