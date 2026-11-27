/**
 * Application : protocole bench.platform/1 (docs/api.md).
 *
 * Démarrage : état relu depuis BENCH_DATA_DIR, écoute éventuelle du socket
 * BENCH_PLATFORM_SOCKET, puis ligne `{"ready":true,"protocol":...}`.
 * Les requêtes de l'entrée standard sont traitées une à une ; à sa
 * fermeture, l'application répond à tout ce qu'elle a reçu puis se termine.
 */
import path from 'node:path'
import { createCoreHost } from './core-host.mjs'
import { serveLines } from './line-channel.mjs'
import { createModuleHost } from './module-host.mjs'
import { REGISTERED_MODULES } from './module-registry.mjs'
import { createRequestRouter } from './request-router.mjs'
import { listenOnSocket } from './socket-listener.mjs'

/** Identifiant du protocole annoncé à la ligne de démarrage. */
export const PROTOCOL_ID = 'bench.platform/1'

/** Répertoire d'état utilisé quand BENCH_DATA_DIR n'est pas posé. */
export const DEFAULT_DATA_DIR = '.data'

/**
 * @typedef {object} PlatformIo
 * @property {Record<string, string | undefined>} env
 * @property {NodeJS.ReadableStream} input requêtes (entrée standard)
 * @property {NodeJS.WritableStream} output ligne de démarrage et réponses
 * @property {NodeJS.WritableStream} errors journal de diagnostic
 * @property {readonly import('./module-registry.mjs').ModuleRegistration[]} [modules]
 */

/**
 * Lance l'application sur les flux donnés.
 * @param {PlatformIo} io
 * @returns {Promise<void>} résolue à la fermeture de l'entrée
 */
export async function startPlatform({ env, input, output, errors, modules = REGISTERED_MODULES }) {
  const dataDir = path.resolve(env.BENCH_DATA_DIR || DEFAULT_DATA_DIR)
  const router = createRequestRouter({
    core: createCoreHost(dataDir),
    modules: createModuleHost(dataDir, modules),
    log: (message) => errors.write(`${message}\n`),
  })
  const route = (request) => router.route(request)
  const socketPath = env.BENCH_PLATFORM_SOCKET
  const listener = socketPath ? await listenOnSocket(socketPath, route) : undefined
  const ready = { ready: true, protocol: PROTOCOL_ID, ...(socketPath ? { socket: socketPath } : {}) }
  output.write(`${JSON.stringify(ready)}\n`)
  await serveLines(input, (text) => output.write(text), route)
  listener?.close()
}
