/**
 * Envelopes of the module responses.
 */

/**
 * Successful response: `{ ok: true, ...body }`, `ok` first.
 * @param {Record<string, unknown>} body
 * @returns {Record<string, unknown>}
 */
export function okResponse(body) {
  return { ok: true, ...body };
}

/**
 * Failed response: `{ ok: false, error }`.
 * @param {string} code
 * @returns {{ ok: false, error: string }}
 */
export function errorResponse(code) {
  return { ok: false, error: code };
}
