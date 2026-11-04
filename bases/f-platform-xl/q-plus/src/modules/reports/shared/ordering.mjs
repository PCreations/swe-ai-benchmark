/** Deterministic comparators. Strings are compared by code points, never by locale. */

/** Compares two strings by Unicode code points. */
export function compareCodePoints(left, right) {
  if (left === right) return 0;
  const a = Array.from(left);
  const b = Array.from(right);
  const shared = Math.min(a.length, b.length);
  for (let index = 0; index < shared; index += 1) {
    const delta = a[index].codePointAt(0) - b[index].codePointAt(0);
    if (delta !== 0) return delta < 0 ? -1 : 1;
  }
  return a.length < b.length ? -1 : 1;
}

/** Comparator on a string field, ascending by code points. */
export function byTextAscending(field) {
  return (a, b) => compareCodePoints(a[field], b[field]);
}

/** Comparator on a numeric field, descending. */
export function byNumberDescending(field) {
  return (a, b) => b[field] - a[field];
}

/** Combines comparators: the first non-zero result wins. */
export function thenBy(...comparators) {
  return (a, b) => {
    for (const comparator of comparators) {
      const result = comparator(a, b);
      if (result !== 0) return result;
    }
    return 0;
  };
}

/**
 * Returns a sorted copy (the input is left untouched).
 * @template T
 */
export function sortedCopy(list, comparator) {
  return [...list].sort(comparator);
}
