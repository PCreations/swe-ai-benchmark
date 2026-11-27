import { cloneJson } from '../shared/collections.mjs';
import { compareCodePoints } from '../shared/ordering.mjs';
import { createRunRecord, HISTORY_CAPACITY } from './run-record.mjs';

/**
 * Own state of the module, partitioned by organization (doc §4): the
 * definitions, the history of executions and the run counter. An
 * organization exists from its first successful write.
 *
 * @typedef {object} OrgState
 * @property {Record<string, DefinitionRecord>} definitions
 * @property {RunRecord[]} runs ascending numbers, at most 100
 * @property {number} run_counter last attributed run number
 */

export function emptyOrgState() {
  return { definitions: {}, runs: [], run_counter: 0 };
}

export class ReportsRepository {
  /** @param {{ orgs?: Record<string, OrgState> } | undefined} initialState */
  constructor(initialState) {
    this.orgs = cloneJson(initialState?.orgs) ?? {};
  }

  /** @returns {OrgState | null} */
  orgState(org) {
    return Object.prototype.hasOwnProperty.call(this.orgs, org) ? this.orgs[org] : null;
  }

  /** @returns {OrgState} */
  ensureOrg(org) {
    if (this.orgState(org) === null) this.orgs[org] = emptyOrgState();
    return this.orgs[org];
  }

  /** @returns {DefinitionRecord | null} */
  definition(org, definitionId) {
    const state = this.orgState(org);
    if (state === null || !Object.prototype.hasOwnProperty.call(state.definitions, definitionId)) return null;
    return state.definitions[definitionId];
  }

  /** @returns {DefinitionRecord[]} sorted by definition_id */
  definitions(org) {
    const state = this.orgState(org);
    if (state === null) return [];
    return Object.values(state.definitions).sort((a, b) => compareCodePoints(a.definition_id, b.definition_id));
  }

  /** @returns {number} */
  definitionCount(org) {
    const state = this.orgState(org);
    return state === null ? 0 : Object.keys(state.definitions).length;
  }

  /** Stores (creates or replaces) a definition record. */
  putDefinition(org, record) {
    this.ensureOrg(org).definitions[record.definition_id] = record;
  }

  /** Records an execution: next number, history trimmed to the 100 most recent. */
  appendRun(org, definition, outcome) {
    const state = this.ensureOrg(org);
    state.run_counter += 1;
    const run = createRunRecord(state.run_counter, definition, outcome);
    state.runs.push(run);
    if (state.runs.length > HISTORY_CAPACITY) state.runs.shift();
    return run;
  }

  /** @returns {RunRecord[]} ascending numbers */
  runs(org) {
    const state = this.orgState(org);
    return state === null ? [] : state.runs;
  }

  /** @returns {{ orgs: Record<string, OrgState> }} JSON-serializable state */
  snapshot() {
    return { orgs: cloneJson(this.orgs) };
  }
}
