import { cloneJson } from '../../shared/json-value.mjs';
import { ORG_SCOPE } from '../scopes.mjs';
import { HISTORY_KINDS } from './history-vocabulary.mjs';

/**
 * Append-only history entry (§6). The eleven fields are always present, in
 * the documented order.
 *
 * @typedef {object} HistoryEntry
 * @property {number} seq
 * @property {string} at
 * @property {'setting'|'flag'} kind
 * @property {string} key
 * @property {string} action
 * @property {string} scope
 * @property {string|null} scope_id
 * @property {unknown} old_value
 * @property {unknown} new_value
 * @property {string} actor
 * @property {number} revision
 *
 * @typedef {Omit<HistoryEntry, 'seq'>} HistoryDraft
 */

/**
 * Draft of a setting entry; `scope` defaults to org for non override
 * actions.
 * @param {{ at: string, key: string, action: string, actor: string, revision: number,
 *   oldValue: unknown, newValue: unknown, scope?: string, scopeId?: string|null }} input
 * @returns {HistoryDraft}
 */
export function settingHistoryDraft(input) {
  return buildDraft(HISTORY_KINDS.SETTING, input);
}

/**
 * Draft of a flag entry (always at org scope).
 * @param {{ at: string, key: string, action: string, actor: string, revision: number,
 *   oldValue: unknown, newValue: unknown }} input
 * @returns {HistoryDraft}
 */
export function flagHistoryDraft(input) {
  return buildDraft(HISTORY_KINDS.FLAG, input);
}

/**
 * @param {string} kind
 * @param {{ at: string, key: string, action: string, actor: string, revision: number,
 *   oldValue: unknown, newValue: unknown, scope?: string, scopeId?: string|null }} input
 * @returns {HistoryDraft}
 */
function buildDraft(kind, input) {
  return {
    at: input.at,
    kind,
    key: input.key,
    action: input.action,
    scope: input.scope ?? ORG_SCOPE,
    scope_id: input.scopeId ?? null,
    old_value: cloneJson(input.oldValue),
    new_value: cloneJson(input.newValue),
    actor: input.actor,
    revision: input.revision,
  };
}

/**
 * Stamps a draft with its sequence number.
 * @param {HistoryDraft} draft
 * @param {number} seq
 * @returns {HistoryEntry}
 */
export function sealHistoryEntry(draft, seq) {
  return { seq, ...draft };
}
