/**
 * Erreur levée quand un instantané relu ne peut pas être restauré
 * (forme inattendue ou incohérence entre enregistrements).
 */
export class CorruptCoreStateError extends Error {
  /**
   * @param {string} reason
   */
  constructor(reason) {
    super(`core state cannot be restored: ${reason}`)
    this.name = 'CorruptCoreStateError'
  }
}

/**
 * Lève une CorruptCoreStateError si la condition est vraie.
 * @param {boolean} condition
 * @param {string} reason
 */
export function rejectStateWhen(condition, reason) {
  if (condition) throw new CorruptCoreStateError(reason)
}
