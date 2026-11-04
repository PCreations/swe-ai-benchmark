/**
 * Argument schemas of `export`, `verify` and `verify_chain` (§6.6 to §6.8).
 */
import { listOfRule } from '../argument-parser.mjs';
import { receivedDataRule } from '../data-payload.mjs';
import {
  MAX_SEQ, actionRule, actorRule, auditOrgRule, choiceRule, eventIdRule, hashRule, instantRule,
  nullableRule, seqRule, severityRule, targetIdRule, targetTypeRule,
} from '../field-rules.mjs';

/** Export formats. */
export const AUDIT_EXPORT_FORMATS = Object.freeze(['jsonl', 'csv']);

/** Default bounds of a seq range. */
export const SEQ_RANGE_DEFAULTS = Object.freeze({ from_seq: 1, to_seq: MAX_SEQ });

/** Most records checked by one `verify_chain`. */
export const MAX_CHAIN_RECORDS = 200;

/** `audit.export`. */
export const EXPORT_EVENTS_SCHEMA = Object.freeze({
  required: { org: auditOrgRule, format: choiceRule(AUDIT_EXPORT_FORMATS, 'format') },
  optional: { from_seq: seqRule, to_seq: seqRule },
  defaults: SEQ_RANGE_DEFAULTS,
});

/** `audit.verify`. */
export const VERIFY_SCHEMA = Object.freeze({
  required: { org: auditOrgRule },
  optional: { from_seq: seqRule, to_seq: seqRule },
  defaults: SEQ_RANGE_DEFAULTS,
});

/** One record of `verify_chain`: exactly the eleven fields of an event view. */
export const CHAIN_RECORD_SCHEMA = Object.freeze({
  required: {
    seq: seqRule,
    at: instantRule,
    actor: actorRule,
    action: actionRule,
    severity: severityRule,
    target_type: targetTypeRule,
    target_id: targetIdRule,
    event_id: nullableRule(eventIdRule),
    data: receivedDataRule,
    prev_hash: hashRule,
    hash: hashRule,
  },
});

/** `audit.verify_chain`. */
export const VERIFY_CHAIN_SCHEMA = Object.freeze({
  required: { org: auditOrgRule, records: listOfRule(CHAIN_RECORD_SCHEMA, 1, MAX_CHAIN_RECORDS) },
  optional: { expected_prev_hash: hashRule },
});
