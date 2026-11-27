/**
 * Mise en forme de nombres à largeur fixe (zéros à gauche), sans Intl.
 */

/**
 * Entier positif sur `width` chiffres au moins.
 * @param {number} value
 * @param {number} width
 */
export function padDigits(value, width) {
  return String(value).padStart(width, '0')
}

/**
 * Entier décimal d'une sous-chaîne composée de chiffres.
 * @param {string} text
 * @param {number} start
 * @param {number} end
 */
export function readDigits(text, start, end) {
  return Number.parseInt(text.slice(start, end), 10)
}
