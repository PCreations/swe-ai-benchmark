/**
 * Response envelopes shared by every crm operation (doc §2.1).
 */

/**
 * Builds a success response: `{ ok: true, ...fields }`.
 * @param {Record<string, unknown>} fields the documented response fields
 * @returns {{ ok: true } & Record<string, unknown>}
 */
export function successResponse(fields) {
  return { ok: true, ...fields };
}

/**
 * Builds a failure response: `{ ok: false, error: code }`.
 * @param {string} code a documented error code
 * @returns {{ ok: false, error: string }}
 */
export function failureResponse(code) {
  return { ok: false, error: code };
}
