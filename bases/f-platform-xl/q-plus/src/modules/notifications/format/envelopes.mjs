/**
 * Response envelopes.
 */

/**
 * @param {Record<string, unknown>} body
 * @returns {Record<string, unknown>}
 */
export function success(body) {
  return { ok: true, ...body };
}

/**
 * @param {string} code
 * @returns {{ ok: false, error: string }}
 */
export function failure(code) {
  return { ok: false, error: code };
}
