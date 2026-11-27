/**
 * Prédicats de typage des arguments reçus en JSON.
 *
 * Les arguments viennent du réseau : rien n'est supposé sur leur type.
 * Ces prédicats sont purs et ne lèvent jamais.
 */

/**
 * Chaîne d'au moins un caractère.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isNonEmptyString(value) {
  return typeof value === 'string' && value.length > 0
}

/**
 * Entier (au sens JSON : nombre sans partie fractionnaire).
 * @param {unknown} value
 * @returns {value is number}
 */
export function isInteger(value) {
  return typeof value === 'number' && Number.isSafeInteger(value)
}

/**
 * Entier compris dans [min, max], bornes incluses.
 * @param {unknown} value
 * @param {number} min
 * @param {number} max
 */
export function isIntegerBetween(value, min, max) {
  return isInteger(value) && value >= min && value <= max
}

/**
 * Objet JSON simple (ni tableau, ni null).
 * @param {unknown} value
 * @returns {value is Record<string, unknown>}
 */
export function isPlainObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/**
 * Valeur absente d'un argument optionnel.
 * @param {unknown} value
 */
export function isAbsent(value) {
  return value === undefined || value === null
}

/**
 * Appartenance à une liste de valeurs admises.
 * @param {unknown} value
 * @param {readonly unknown[]} allowed
 */
export function isOneOf(value, allowed) {
  return allowed.includes(value)
}
