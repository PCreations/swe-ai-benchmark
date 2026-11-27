/**
 * Argument schemas of `audit.append` and `audit.append_batch` (§6.1, §6.2).
 */
import { invalidAuditArgument } from '../../errors/audit-error.mjs';
import { DEFAULT_SEVERITY } from '../../domain/severity.mjs';
import { listOfRule } from '../argument-parser.mjs';
import { storedDataRule } from '../data-payload.mjs';
import { actionRule, actorRule, auditOrgRule, eventIdRule, severityRule, targetIdRule, targetTypeRule } from '../field-rules.mjs';

/** Largest batch. */
export const MAX_BATCH_SIZE = 50;

/** Fields of an event to append, without `org`. */
export const EVENT_INPUT_SCHEMA = Object.freeze({
  required: { actor: actorRule, action: actionRule, target_type: targetTypeRule, target_id: targetIdRule },
  optional: { severity: severityRule, data: storedDataRule, event_id: eventIdRule },
  defaults: { severity: DEFAULT_SEVERITY },
});

/** `audit.append`. */
export const APPEND_SCHEMA = Object.freeze({
  required: { org: auditOrgRule, ...EVENT_INPUT_SCHEMA.required },
  optional: EVENT_INPUT_SCHEMA.optional,
  defaults: EVENT_INPUT_SCHEMA.defaults,
});

/**
 * Shape refinement of a batch: two items cannot share an `event_id`.
 * @param {{events: Array<{event_id?: string}>}} parsed
 */
export function ensureDistinctBatchEventIds(parsed) {
  const ids = parsed.events.map((item) => item.event_id).filter((id) => id !== undefined);
  if (new Set(ids).size !== ids.length) {
    throw invalidAuditArgument('two batch items share an event_id');
  }
}

/** `audit.append_batch`. */
export const APPEND_BATCH_SCHEMA = Object.freeze({
  required: { org: auditOrgRule, events: listOfRule(EVENT_INPUT_SCHEMA, 1, MAX_BATCH_SIZE) },
  refine: ensureDistinctBatchEventIds,
});
