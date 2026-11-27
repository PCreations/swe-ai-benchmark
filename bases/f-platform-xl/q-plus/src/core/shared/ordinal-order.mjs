/**
 * Comparaison ordinale des chaînes par unités de code UTF-16, soit l'ordre
 * de l'opérateur `<` de JavaScript (P11.R2). Indépendante de la locale.
 */

/**
 * Comparateur ordinal pour Array.prototype.sort.
 * @param {string} left
 * @param {string} right
 * @returns {-1 | 0 | 1}
 */
export function compareOrdinal(left, right) {
  if (left < right) return -1
  if (left > right) return 1
  return 0
}

/**
 * Comparateur numérique croissant.
 * @param {number} left
 * @param {number} right
 */
export function compareAscending(left, right) {
  return left - right
}
