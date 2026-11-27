/**
 * Fabrique des réponses du contrat : `{ ok: true, ... }` ou
 * `{ ok: false, error }` (docs/api.md, « Forme générale »).
 */

/**
 * Réponse de succès portant les champs donnés.
 * @param {Record<string, unknown>} fields
 * @returns {{ ok: true } & Record<string, unknown>}
 */
export function successResponse(fields) {
  return { ok: true, ...fields }
}

/**
 * Réponse d'erreur.
 * @param {string} code
 * @returns {{ ok: false, error: string }}
 */
export function errorResponse(code) {
  return { ok: false, error: code }
}

/**
 * Indique si une réponse porte l'erreur `code`.
 * @param {{ ok: boolean, error?: string }} response
 * @param {string} code
 */
export function hasErrorCode(response, code) {
  return response.ok === false && response.error === code
}
