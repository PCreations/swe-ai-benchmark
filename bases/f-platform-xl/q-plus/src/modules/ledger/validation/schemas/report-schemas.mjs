/**
 * Argument schemas of the reporting operations (§4.13 to §4.15).
 */
import { ledgerCursorRule } from '../cursor-rules.mjs';
import { accountCodeRule, booleanRule, dateRule, enumRule, integerRule, orgRule, periodRule } from '../rules.mjs';

/** Export formats of the journal. */
export const EXPORT_FORMATS = Object.freeze(['csv', 'fixed', 'json']);

/** Default page size of the account ledger. */
export const DEFAULT_LEDGER_PAGE_SIZE = 50;

/** Largest page size of the account ledger. */
export const MAX_LEDGER_PAGE_SIZE = 200;

/** `ledger.trial_balance`. */
export const TRIAL_BALANCE_SCHEMA = Object.freeze({
  required: { org: orgRule, from: periodRule, to: periodRule },
  optional: { include_zero: booleanRule },
  defaults: { include_zero: false },
});

/** `ledger.account_ledger`. */
export const ACCOUNT_LEDGER_SCHEMA = Object.freeze({
  required: { org: orgRule, account: accountCodeRule, from: dateRule, to: dateRule },
  optional: { limit: integerRule(1, MAX_LEDGER_PAGE_SIZE), cursor: ledgerCursorRule },
  defaults: { limit: DEFAULT_LEDGER_PAGE_SIZE },
});

/** `ledger.export`. */
export const EXPORT_SCHEMA = Object.freeze({
  required: { org: orgRule, format: enumRule(EXPORT_FORMATS), from: dateRule, to: dateRule },
});
