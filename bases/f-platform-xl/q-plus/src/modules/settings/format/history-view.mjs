import { cloneJson } from '../shared/json-value.mjs';

/**
 * History entry view: the eleven fields of §6, in order.
 */

/**
 * @param {HistoryEntry} entry
 * @returns {Record<string, unknown>}
 */
export function toHistoryEntryView(entry) {
  return {
    seq: entry.seq,
    at: entry.at,
    kind: entry.kind,
    key: entry.key,
    action: entry.action,
    scope: entry.scope,
    scope_id: entry.scope_id,
    old_value: cloneJson(entry.old_value),
    new_value: cloneJson(entry.new_value),
    actor: entry.actor,
    revision: entry.revision,
  };
}
