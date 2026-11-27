/**
 * Aiguillage d'une requête du protocole : une opération '<id>.<verbe>'
 * va au module de fond <id>, toute autre au cœur F-PLATFORM.
 */

/** Réponse quand un traitement échoue de façon imprévue. */
export const INTERNAL_ERROR = Object.freeze({ ok: false, error: 'INTERNAL_ERROR' })

/**
 * Indique si l'opération est une opération de fond ('<id>.<verbe>').
 * @param {unknown} op
 */
export function isBackgroundOperation(op) {
  return typeof op === 'string' && op.includes('.')
}

/**
 * Routeur des requêtes vers le cœur ou les modules.
 * @param {{ core: { handle: Function }, modules: { handle: Function }, log?: (message: string) => void }} hosts
 */
export function createRequestRouter({ core, modules, log = () => {} }) {
  return {
    /**
     * Réponse d'une requête décodée.
     * @param {Record<string, unknown>} request
     */
    route(request) {
      try {
        return isBackgroundOperation(request.op) ? modules.handle(request) : core.handle(request)
      } catch (error) {
        log(`request ${String(request.id)} failed: ${error instanceof Error ? error.stack : String(error)}`)
        return { ...INTERNAL_ERROR }
      }
    },
  }
}
