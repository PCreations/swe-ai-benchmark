/**
 * Grouped counts of `audit.count` (§6.5): groups sorted by count descending then key ascending
 * (code points), truncated to `top`.
 */
import { compareByCodePoints } from '../domain/compare.mjs';

/** Length of a `day` key (`AAAA-MM-JJ`). */
const DAY_KEY_LENGTH = 10;

/**
 * Grouping key of an event.
 * @param {AuditEvent} event
 * @param {string} groupBy actor, action, target_type, severity or day
 * @returns {string}
 */
export function groupKeyOf(event, groupBy) {
  return groupBy === 'day' ? event.at.slice(0, DAY_KEY_LENGTH) : event[groupBy];
}

/**
 * Counts events per key.
 * @param {AuditEvent[]} events
 * @param {string} groupBy
 * @returns {Map<string, number>}
 */
export function tallyByKey(events, groupBy) {
  const counts = new Map();
  for (const event of events) {
    const key = groupKeyOf(event, groupBy);
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return counts;
}

/**
 * Order of groups: count descending, then key ascending.
 * @param {{key: string, count: number}} left
 * @param {{key: string, count: number}} right
 * @returns {number}
 */
export function compareGroups(left, right) {
  return right.count - left.count || compareByCodePoints(left.key, right.key);
}

/**
 * Top groups and the count left outside them.
 * @param {AuditEvent[]} events
 * @param {string} groupBy
 * @param {number} top
 * @returns {{groups: Array<{key: string, count: number}>, other: number}}
 */
export function topGroups(events, groupBy, top) {
  const groups = [...tallyByKey(events, groupBy)]
    .map(([key, count]) => ({ key, count }))
    .sort(compareGroups)
    .slice(0, top);
  const shown = groups.reduce((sum, group) => sum + group.count, 0);
  return { groups, other: events.length - shown };
}
