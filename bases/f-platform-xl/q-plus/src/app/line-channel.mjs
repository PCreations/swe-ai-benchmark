/**
 * Cadrage du protocole bench.platform/1 sur un flux : une requête JSON par
 * ligne, une ligne `{"id", "response"}` par requête, dans l'ordre.
 */
import readline from 'node:readline'

/** Réponse à une ligne qui n'est pas un objet JSON. */
export const MALFORMED_REQUEST = Object.freeze({ ok: false, error: 'INVALID_ARGUMENT' })

/**
 * Réponse à une ligne du flux.
 * @param {string} line
 * @param {(request: Record<string, unknown>) => object} route
 */
export function answerLine(line, route) {
  let request
  try {
    request = JSON.parse(line)
  } catch {
    return { id: null, response: { ...MALFORMED_REQUEST } }
  }
  const isObject = typeof request === 'object' && request !== null && !Array.isArray(request)
  if (!isObject) return { id: null, response: { ...MALFORMED_REQUEST } }
  return { id: request.id ?? null, response: route(request) }
}

/**
 * Sert un flux jusqu'à sa fermeture ; la promesse se résout quand toutes
 * les lignes reçues ont eu leur réponse.
 * @param {NodeJS.ReadableStream} input
 * @param {(text: string) => void} write
 * @param {(request: Record<string, unknown>) => object} route
 * @returns {Promise<void>}
 */
export function serveLines(input, write, route) {
  const reader = readline.createInterface({ input, crlfDelay: Infinity })
  reader.on('line', (line) => {
    if (line.trim().length > 0) write(`${JSON.stringify(answerLine(line, route))}\n`)
  })
  return new Promise((resolve) => reader.once('close', resolve))
}
