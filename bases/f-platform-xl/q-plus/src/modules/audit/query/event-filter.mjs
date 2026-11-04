/**
 * Common filters of `query` and `count` (§5), combined with AND.
 */
import { isAtLeastSeverity } from '../domain/severity.mjs';

/**
 * @typedef {object} EventFilters
 * @property {string} [actor]
 * @property {string} [action_prefix]
 * @property {string} [target_type]
 * @property {string} [target_id]
 * @property {string} [severity_min]
 * @property {string} [from] inclusive
 * @property {string} [to] exclusive
 */

/**
 * Segment-wise prefix: the action equals the prefix or starts with `prefix + "."`.
 * @param {string} action
 * @param {string} prefix
 * @returns {boolean}
 */
export function actionHasPrefix(action, prefix) {
  return action === prefix || action.startsWith(`${prefix}.`);
}

/**
 * @param {AuditEvent} event
 * @param {EventFilters} filters
 * @returns {boolean}
 */
export function matchesIdentityFilters(event, filters) {
  return (filters.actor === undefined || event.actor === filters.actor)
    && (filters.action_prefix === undefined || actionHasPrefix(event.action, filters.action_prefix))
    && (filters.target_type === undefined || event.target_type === filters.target_type)
    && (filters.target_id === undefined || event.target_id === filters.target_id);
}

/**
 * @param {AuditEvent} event
 * @param {EventFilters} filters
 * @returns {boolean}
 */
export function matchesTimeAndSeverity(event, filters) {
  return (filters.severity_min === undefined || isAtLeastSeverity(event.severity, filters.severity_min))
    && (filters.from === undefined || event.at >= filters.from)
    && (filters.to === undefined || event.at < filters.to);
}

/**
 * Whether an event passes every present filter.
 * @param {AuditEvent} event
 * @param {EventFilters} filters
 * @returns {boolean}
 */
export function eventPassesFilters(event, filters) {
  return matchesIdentityFilters(event, filters) && matchesTimeAndSeverity(event, filters);
}

/**
 * Retained events passing the filters, by increasing seq.
 * @param {OrganizationLog} log
 * @param {EventFilters} filters
 * @returns {AuditEvent[]}
 */
export function filterRetainedEvents(log, filters) {
  return log.events.filter((event) => eventPassesFilters(event, filters));
}
