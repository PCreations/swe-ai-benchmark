/**
 * Comparator combinators used to express the documented sort orders.
 *
 * @template T
 * @typedef {(left: T, right: T) => number} Comparator
 */

/**
 * Compares by a numeric key.
 * @template T
 * @param {(item: T) => number} keyOf
 * @returns {Comparator<T>}
 */
export function byNumber(keyOf) {
  return (left, right) => keyOf(left) - keyOf(right);
}

/**
 * Compares strings that share a fixed width format (such as UTC instants),
 * for which code unit order equals chronological order.
 * @template T
 * @param {(item: T) => string} keyOf
 * @returns {Comparator<T>}
 */
export function byFixedWidthText(keyOf) {
  return (left, right) => {
    const a = keyOf(left);
    const b = keyOf(right);
    if (a === b) return 0;
    return a < b ? -1 : 1;
  };
}

/**
 * Chains comparators: the first non-zero answer wins.
 * @template T
 * @param {...Comparator<T>} comparators
 * @returns {Comparator<T>}
 */
export function thenBy(...comparators) {
  return (left, right) => {
    for (const comparator of comparators) {
      const order = comparator(left, right);
      if (order !== 0) return order;
    }
    return 0;
  };
}
