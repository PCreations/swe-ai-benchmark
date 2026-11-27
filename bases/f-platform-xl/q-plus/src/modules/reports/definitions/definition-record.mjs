import { cloneJson } from '../shared/collections.mjs';
import { firstOccurrenceAtOrAfter } from './schedule-occurrences.mjs';

/**
 * Stored definition of a report (doc §4.1) and its view.
 *
 * @typedef {object} DefinitionRecord
 * @property {string} definition_id
 * @property {string} report
 * @property {string} title
 * @property {object} params stored as provided (unresolved, no defaults)
 * @property {number} version
 * @property {{ every: string, start: string, next_run: string } | null} schedule
 * @property {string} created_at
 * @property {string} updated_at
 * @property {number} run_count
 * @property {string | null} last_run_at
 *
 * @typedef {object} DefinitionInput validated arguments of save_definition
 * @property {string} definition_id
 * @property {string} report
 * @property {string} title normalized
 * @property {object} params
 * @property {{ every: string, start: string } | null} schedule
 */

/**
 * Stored planification with its next occurrence `>= at`.
 * @param {{ every: string, start: string } | null} schedule
 * @returns {{ every: string, start: string, next_run: string } | null}
 */
export function plannedSchedule(schedule, at) {
  if (schedule === null) return null;
  const base = { every: schedule.every, start: schedule.start };
  return { ...base, next_run: firstOccurrenceAtOrAfter(base, at) };
}

/** A new definition (version 1, never run). */
export function createDefinitionRecord(input, at) {
  return {
    definition_id: input.definition_id,
    report: input.report,
    title: input.title,
    params: cloneJson(input.params),
    version: 1,
    schedule: plannedSchedule(input.schedule, at),
    created_at: at,
    updated_at: at,
    run_count: 0,
    last_run_at: null,
  };
}

/**
 * Replacement of a definition: report, params, title and schedule replaced,
 * version + 1; creation date and run statistics kept.
 */
export function replaceDefinitionRecord(existing, input, at) {
  return {
    ...createDefinitionRecord(input, at),
    version: existing.version + 1,
    created_at: existing.created_at,
    run_count: existing.run_count,
    last_run_at: existing.last_run_at,
  };
}

/** The record after one recorded run at `at`. */
export function definitionAfterRun(record, at) {
  return { ...record, run_count: record.run_count + 1, last_run_at: at };
}

/** The « vue définition » (a fresh JSON value). */
export function definitionView(record) {
  return cloneJson(record);
}
