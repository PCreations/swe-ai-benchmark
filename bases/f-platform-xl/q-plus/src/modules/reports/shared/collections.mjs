/** Small collection helpers shared by the report builders. */

/**
 * Returns the group stored under `key`, creating it with `create()` if absent.
 * @template K, V
 */
export function groupFor(groups, key, create) {
  let group = groups.get(key);
  if (group === undefined) {
    group = create();
    groups.set(key, group);
  }
  return group;
}

/** Builds an object whose listed fields are all zero. */
export function zeroCounters(fields) {
  const counters = {};
  for (const field of fields) counters[field] = 0;
  return counters;
}

/** Adds the listed numeric fields of `source` into `target` (mutates target). */
export function addCounters(target, source, fields) {
  for (const field of fields) target[field] += source[field];
  return target;
}

/** Sums the listed fields across rows into a fresh counters object. */
export function sumCounters(rows, fields) {
  const totals = zeroCounters(fields);
  for (const row of rows) addCounters(totals, row, fields);
  return totals;
}

/** Copies the listed fields of an object, in the listed order. */
export function pickFields(source, fields) {
  const copy = {};
  for (const field of fields) copy[field] = source[field];
  return copy;
}

/**
 * Deep copy of a JSON value.
 * @template T
 */
export function cloneJson(value) {
  return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
}

/** Number of distinct values of `field` in rows. */
export function countDistinct(rows, field) {
  return new Set(rows.map((row) => row[field])).size;
}
