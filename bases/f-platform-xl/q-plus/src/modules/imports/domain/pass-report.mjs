import { copyErrorEntry } from './error-entry.mjs';

/**
 * Reports of a pass and their summaries (doc §6.2, §7.2).
 */

/** Kinds of report. */
export const ReportKind = Object.freeze({ VALIDATE: 'validate', APPLY: 'apply' });

/** Application modes. */
export const ApplyMode = Object.freeze({ ATOMIC: 'atomic', PARTIAL: 'partial' });

/**
 * @typedef {object} PassOutcome
 * @property {number} records
 * @property {number} valid
 * @property {number} invalid
 * @property {import('./error-entry.mjs').ErrorEntry[]} errors
 */

/**
 * @typedef {PassOutcome & { kind: string, mode: string | null, applied: number }} PassReport
 */

/**
 * Builds a stored report from a pass outcome.
 * @param {PassOutcome} outcome
 * @param {{ kind: string, mode: string | null, applied: number }} context
 * @returns {PassReport}
 */
export function newPassReport(outcome, context) {
  return {
    kind: context.kind,
    mode: context.mode,
    records: outcome.records,
    valid: outcome.valid,
    invalid: outcome.invalid,
    applied: context.applied,
    errors: outcome.errors.map(copyErrorEntry),
  };
}

/**
 * Summary of a report, as shown in the import view.
 * @param {PassReport} report
 * @returns {object}
 */
export function reportSummary(report) {
  return {
    kind: report.kind,
    mode: report.mode,
    records: report.records,
    valid: report.valid,
    invalid: report.invalid,
    applied: report.applied,
    error_count: report.errors.length,
  };
}

/**
 * The first error entries of a report (at most `count`).
 * @param {PassReport} report
 * @param {number} count
 * @returns {import('./error-entry.mjs').ErrorEntry[]}
 */
export function firstErrorEntries(report, count) {
  return report.errors.slice(0, count).map(copyErrorEntry);
}

/**
 * Page of error entries from `offset`, with the next offset or null.
 * @param {PassReport} report
 * @param {number} offset
 * @param {number} limit
 * @returns {{ entries: import('./error-entry.mjs').ErrorEntry[], nextOffset: number | null }}
 */
export function errorEntriesPage(report, offset, limit) {
  const total = report.errors.length;
  const entries = report.errors.slice(offset, offset + limit).map(copyErrorEntry);
  return { entries, nextOffset: offset + limit < total ? offset + limit : null };
}
