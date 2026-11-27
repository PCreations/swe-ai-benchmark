/**
 * Arithmétique entière exacte sur les montants en centimes.
 *
 * Les produits intermédiaires (A x k x t, R x C) dépassent 2^53 pour des
 * montants proches des plafonds du contrat : ils sont calculés en BigInt,
 * puis le quotient (toujours borné par un montant) revient en Number.
 */

/**
 * floor(numerator / denominator) pour des entiers positifs, en BigInt.
 * @param {bigint} numerator
 * @param {bigint} denominator
 * @returns {number}
 */
export function floorDivide(numerator, denominator) {
  return Number(numerator / denominator)
}

/**
 * floor(a x b / c), sans perte de précision.
 * @param {number} a
 * @param {number} b
 * @param {number} c diviseur strictement positif
 * @returns {number}
 */
export function multiplyThenFloorDivide(a, b, c) {
  return floorDivide(BigInt(a) * BigInt(b), BigInt(c))
}

/**
 * floor(product(factors) / divisor), sans perte de précision.
 * @param {number[]} factors
 * @param {number} divisor diviseur strictement positif
 * @returns {number}
 */
export function productFloorDivide(factors, divisor) {
  const product = factors.reduce((acc, factor) => acc * BigInt(factor), 1n)
  return floorDivide(product, BigInt(divisor))
}

/**
 * Arrondi demi vers le haut de value x rate / scale :
 * floor((value x rate + scale / 2) / scale).
 * @param {number} value
 * @param {number} rate
 * @param {number} scale
 * @returns {number}
 */
export function roundHalfUpScaled(value, rate, scale) {
  const half = BigInt(scale) / 2n
  return floorDivide(BigInt(value) * BigInt(rate) + half, BigInt(scale))
}

/**
 * Somme d'une liste d'entiers.
 * @param {number[]} values
 */
export function sumOf(values) {
  return values.reduce((acc, value) => acc + value, 0)
}
