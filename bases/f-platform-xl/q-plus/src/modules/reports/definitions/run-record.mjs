import { padNumber } from '../time/calendar.mjs';

/**
 * Execution records of the history (doc §4.3).
 *
 * @typedef {object} RunRecord
 * @property {string} run_id
 * @property {string} definition_id
 * @property {number} version
 * @property {string} report
 * @property {'manual' | 'schedule'} trigger
 * @property {string | null} scheduled_for
 * @property {string} at
 * @property {'ok' | 'error'} status
 * @property {string | null} error
 * @property {number | null} row_count
 */

/** Number of executions kept per organization. */
export const HISTORY_CAPACITY = 100;

/** `RUN-` + number on at least 6 digits. */
export function formatRunId(number) {
  return `RUN-${padNumber(number, 6)}`;
}

/** Number of a run identifier, as a BigInt (cursors may hold any digit count). */
export function runNumberOf(runId) {
  return BigInt(runId.slice(4));
}

/**
 * Builds a run record of a definition.
 * @param {{ trigger: string, scheduled_for: string | null, at: string, error: string | null, row_count: number | null }} outcome
 */
export function createRunRecord(number, definition, outcome) {
  return {
    run_id: formatRunId(number),
    definition_id: definition.definition_id,
    version: definition.version,
    report: definition.report,
    trigger: outcome.trigger,
    scheduled_for: outcome.scheduled_for,
    at: outcome.at,
    status: outcome.error === null ? 'ok' : 'error',
    error: outcome.error,
    row_count: outcome.row_count,
  };
}

/** The « vue exécution »: the ten fields, exactly. */
export function runView(run) {
  return { ...run };
}
