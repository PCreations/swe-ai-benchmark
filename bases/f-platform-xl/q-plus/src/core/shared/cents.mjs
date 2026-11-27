/**
 * Montants en centimes : entiers >= 0, jamais de flottant (docs/api.md,
 * « Grandeurs »). Un montant négatif ou fractionnaire est une erreur de
 * programmation : il lève InvalidCentsError (jamais une réponse du contrat).
 */
import { isInteger } from './guards.mjs'

/** Montant hors du domaine des centimes. */
export class InvalidCentsError extends Error {
  /**
   * @param {string} label grandeur concernée
   * @param {unknown} value
   */
  constructor(label, value) {
    super(`${label} must be a non-negative integer number of cents, got ${String(value)}`)
    this.name = 'InvalidCentsError'
  }
}

/**
 * Indique si une valeur est un montant valide.
 * @param {unknown} value
 * @returns {value is number}
 */
export function isCents(value) {
  return isInteger(value) && value >= 0
}

/**
 * Rend le montant s'il est valide, lève sinon.
 * @param {number} value
 * @param {string} label
 * @returns {number}
 */
export function assertCents(value, label) {
  if (!isCents(value)) throw new InvalidCentsError(label, value)
  return value
}
