/**
 * Codes d'erreur du contrat F-PLATFORM (docs/api.md, « Vocabulaire ») et
 * refus typé levé par les opérations.
 *
 * Une opération contrôle ses arguments puis lève une `OperationRefusal`
 * dès qu'un contrôle échoue : le pipeline la convertit en
 * `{ ok: false, error }`. Aucun effet n'a lieu avant le dernier contrôle.
 */

/** Codes d'erreur en vigueur à P12. */
export const ERROR_CODES = Object.freeze({
  ALREADY_BOOKED: 'ALREADY_BOOKED',
  ALREADY_CANCELLED: 'ALREADY_CANCELLED',
  ALREADY_EXISTS: 'ALREADY_EXISTS',
  FORBIDDEN: 'FORBIDDEN',
  GROUP_TOO_LARGE: 'GROUP_TOO_LARGE',
  INVALID_ARGUMENT: 'INVALID_ARGUMENT',
  NOT_FOUND: 'NOT_FOUND',
  SLOT_CLOSED: 'SLOT_CLOSED',
  SUSPENDED: 'SUSPENDED',
})

/** Refus d'une opération : porte le code d'erreur de la réponse. */
export class OperationRefusal extends Error {
  /**
   * @param {string} code code d'erreur du contrat
   */
  constructor(code) {
    super(`operation refused: ${code}`)
    this.name = 'OperationRefusal'
    this.code = code
  }
}

/**
 * Lève un refus portant `code`.
 * @param {string} code
 * @returns {never}
 */
export function refuse(code) {
  throw new OperationRefusal(code)
}

/**
 * Lève un refus si la condition est vraie.
 * @param {boolean} condition
 * @param {string} code
 */
export function refuseWhen(condition, code) {
  if (condition) refuse(code)
}

/**
 * Indique si une valeur est un refus d'opération.
 * @param {unknown} value
 * @returns {value is OperationRefusal}
 */
export function isOperationRefusal(value) {
  return value instanceof OperationRefusal
}
