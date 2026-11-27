/**
 * A closed list of values with a canonical order (locales, categories,
 * channels…). Gives membership, rank and canonical sorting.
 */

/**
 * @param {readonly string[]} values in canonical order
 * @returns {Readonly<{ values: readonly string[], has: (value: unknown) => boolean,
 *   rank: (value: string) => number, sort: (values: readonly string[]) => string[] }>}
 */
export function canonicalList(values) {
  const frozen = Object.freeze([...values]);
  return Object.freeze({
    values: frozen,
    has: (value) => typeof value === 'string' && frozen.includes(value),
    rank: (value) => frozen.indexOf(value),
    sort: (subset) => frozen.filter((value) => subset.includes(value)),
  });
}
