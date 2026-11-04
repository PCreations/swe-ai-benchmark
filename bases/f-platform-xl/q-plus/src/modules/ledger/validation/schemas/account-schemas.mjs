/**
 * Argument schemas of the chart of accounts operations (§4.1 to §4.3).
 */
import { ACCOUNT_STATUSES, ACCOUNT_STATUS_FILTERS, ACCOUNT_TYPES } from '../../domain/account-types.mjs';
import { requireAnyOf } from '../arg-parser.mjs';
import { accountCodeRule, enumRule, orgRule, textRule } from '../rules.mjs';

/** Bounds of an account name, in code points. */
export const ACCOUNT_NAME_BOUNDS = Object.freeze({ min: 1, max: 80 });

/** Rule of an account name. */
const accountNameRule = textRule(ACCOUNT_NAME_BOUNDS.min, ACCOUNT_NAME_BOUNDS.max);

/** `ledger.create_account`: every field required. */
export const CREATE_ACCOUNT_SCHEMA = Object.freeze({
  required: {
    org: orgRule,
    code: accountCodeRule,
    name: accountNameRule,
    type: enumRule(ACCOUNT_TYPES),
  },
});

/** `ledger.update_account`: at least one of `name`, `type`, `status`. */
export const UPDATE_ACCOUNT_SCHEMA = Object.freeze({
  required: { org: orgRule, code: accountCodeRule },
  optional: {
    name: accountNameRule,
    type: enumRule(ACCOUNT_TYPES),
    status: enumRule(ACCOUNT_STATUSES),
  },
  refine: requireAnyOf(['name', 'type', 'status']),
});

/** `ledger.list_accounts`: optional type and status filters. */
export const LIST_ACCOUNTS_SCHEMA = Object.freeze({
  required: { org: orgRule },
  optional: {
    type: enumRule(ACCOUNT_TYPES),
    status: enumRule(ACCOUNT_STATUS_FILTERS),
  },
  defaults: { status: 'all' },
});
