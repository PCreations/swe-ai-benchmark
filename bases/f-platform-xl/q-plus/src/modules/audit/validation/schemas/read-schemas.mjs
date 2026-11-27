/**
 * Argument schemas of `get`, `query` and `count` (§6.3 to §6.5).
 */
import { auditOrgRule, choiceRule, seqRule, wholeNumberRule } from '../field-rules.mjs';
import { FILTER_FIELD_RULES, ensureTargetIdHasType } from '../filter-fields.mjs';
import { ensureCursorOrder, queryCursorRule } from '../query-cursor.mjs';

/** Sort orders of `query`. */
export const QUERY_ORDERS = Object.freeze(['asc', 'desc']);

/** Grouping keys of `count`. */
export const GROUP_BY_FIELDS = Object.freeze(['actor', 'action', 'target_type', 'severity', 'day']);

/** `audit.get`. */
export const GET_EVENT_SCHEMA = Object.freeze({
  required: { org: auditOrgRule, seq: seqRule },
});

/** `audit.query`. */
export const QUERY_SCHEMA = Object.freeze({
  required: { org: auditOrgRule },
  optional: {
    ...FILTER_FIELD_RULES,
    order: choiceRule(QUERY_ORDERS, 'order'),
    limit: wholeNumberRule(1, 100, 'limit'),
    cursor: queryCursorRule,
  },
  defaults: { order: 'desc', limit: 20 },
  refine: (parsed) => {
    ensureTargetIdHasType(parsed);
    ensureCursorOrder(parsed);
  },
});

/** `audit.count`. */
export const COUNT_SCHEMA = Object.freeze({
  required: { org: auditOrgRule, group_by: choiceRule(GROUP_BY_FIELDS, 'group_by') },
  optional: { ...FILTER_FIELD_RULES, top: wholeNumberRule(1, 100, 'top') },
  defaults: { top: 20 },
  refine: ensureTargetIdHasType,
});
