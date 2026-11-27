/**
 * Connexions multiples (BENCH_PLATFORM_SOCKET) : chaque connexion au socket
 * Unix est un client indépendant, au même cadrage que l'entrée standard.
 * Le traitement d'une requête est synchrone, donc atomique.
 */
import fs from 'node:fs'
import net from 'node:net'
import { serveLines } from './line-channel.mjs'

/**
 * Écoute sur le chemin donné ; se résout quand l'écoute est prête.
 * @param {string} socketPath
 * @param {(request: Record<string, unknown>) => object} route
 * @returns {Promise<{ close: () => void }>}
 */
export function listenOnSocket(socketPath, route) {
  fs.rmSync(socketPath, { force: true })
  const connections = new Set()
  const server = net.createServer((connection) => {
    connections.add(connection)
    connection.on('error', () => connection.destroy())
    serveLines(connection, (text) => connection.write(text), route).then(() => {
      connections.delete(connection)
      connection.end()
    })
  })
  const close = () => {
    server.close()
    for (const connection of connections) connection.end()
  }
  return new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(socketPath, () => resolve({ close }))
  })
}
