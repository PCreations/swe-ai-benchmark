// Bout en bout : connexions multiples sur BENCH_PLATFORM_SOCKET.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import net from 'node:net'
import path from 'node:path'
import readline from 'node:readline'
import { ROOT, request, temporaryDirectory } from './support.mjs'

/** Envoie des requêtes sur une connexion et rend les réponses. */
function exchange(socketPath, requests) {
  return new Promise((resolve, reject) => {
    const connection = net.createConnection(socketPath)
    const responses = []
    readline.createInterface({ input: connection }).on('line', (line) => {
      responses.push(JSON.parse(line))
      if (responses.length === requests.length) connection.end()
    })
    connection.on('error', reject)
    connection.on('close', () => resolve(responses))
    connection.write(requests.map((item) => JSON.stringify(item)).join('\n') + '\n')
  })
}

test('le socket est écouté avant la ligne de démarrage ; chaque connexion est un client', async () => {
  const dataDir = temporaryDirectory()
  const socketPath = path.join(dataDir, 'platform.sock')
  const child = spawn(process.execPath, ['candidate.mjs'], { cwd: ROOT, env: { ...process.env, BENCH_DATA_DIR: dataDir, BENCH_PLATFORM_SOCKET: socketPath } })
  const lines = readline.createInterface({ input: child.stdout })
  const iterator = lines[Symbol.asyncIterator]()
  const ready = JSON.parse((await iterator.next()).value)
  assert.deepEqual(ready, { ready: true, protocol: 'bench.platform/1', socket: socketPath })
  const studio = { tenant: 't', actor: 'o' }
  const first = await exchange(socketPath, [request('a1', 'create_tenant', { tenant_id: 't', owner_id: 'o' })])
  const both = await Promise.all([
    exchange(socketPath, [request('b1', 'create_slot', { slot_id: 's', capacity: 1, starts_at: '2047-02-01T10:00:00Z' }, studio)]),
    exchange(socketPath, [request('c1', 'get_slot', { slot_id: 'zz' }, studio)]),
  ])
  assert.deepEqual(first, [{ id: 'a1', response: { ok: true, tenant_id: 't' } }])
  assert.deepEqual(both[0], [{ id: 'b1', response: { ok: true, slot_id: 's' } }])
  assert.deepEqual(both[1], [{ id: 'c1', response: { ok: false, error: 'NOT_FOUND' } }])
  child.stdin.end(JSON.stringify(request('d1', 'get_slot', { slot_id: 's' }, studio)) + '\n')
  const last = JSON.parse((await iterator.next()).value)
  assert.equal(last.response.capacity, 1)
  await new Promise((resolve) => child.on('close', resolve))
})
