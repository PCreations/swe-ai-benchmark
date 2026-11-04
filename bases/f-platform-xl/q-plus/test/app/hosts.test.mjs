// Application : hôte du cœur (journal, instantané), fichiers de données, routeur, cadrage par lignes.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { PassThrough } from 'node:stream'
import { createCoreHost } from '../../src/app/core-host.mjs'
import { appendJsonLine, readJsonFile, readJsonLines, writeJsonAtomically } from '../../src/app/data-files.mjs'
import { createRequestRouter, INTERNAL_ERROR, isBackgroundOperation } from '../../src/app/request-router.mjs'
import { answerLine, serveLines } from '../../src/app/line-channel.mjs'
import { startPlatform } from '../../src/app/main.mjs'
import { temporaryDirectory } from './support.mjs'

test('hôte du cœur : seules les écritures sont journalisées ; une ligne tronquée est ignorée', () => {
  const dataDir = temporaryDirectory()
  const host = createCoreHost(dataDir)
  host.handle({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args: { tenant_id: 't', owner_id: 'o' } })
  host.handle({ op: 'get_slot', at: '2047-01-02T09:00:00Z', tenant: 't', actor: 'o', args: { slot_id: 'x' } })
  const journal = path.join(dataDir, 'core', 'journal.ndjson')
  assert.equal(readJsonLines(journal).length, 1)
  fs.appendFileSync(journal, '{"op":"create_ten')
  const restarted = createCoreHost(dataDir)
  assert.deepEqual(restarted.handle({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args: { tenant_id: 't', owner_id: 'o' } }), {
    ok: false,
    error: 'ALREADY_EXISTS',
  })
})

test('fichiers de données : JSON atomique et journal en lignes', () => {
  const dir = temporaryDirectory()
  const file = path.join(dir, 'nested', 'state.json')
  assert.equal(readJsonFile(file), undefined)
  writeJsonAtomically(file, { a: 1 })
  assert.deepEqual(readJsonFile(file), { a: 1 })
  assert.deepEqual(readJsonLines(path.join(dir, 'none.ndjson')), [])
  appendJsonLine(path.join(dir, 'j.ndjson'), { b: 2 })
  assert.deepEqual(readJsonLines(path.join(dir, 'j.ndjson')), [{ b: 2 }])
})

test('routeur : opérations de fond vers les modules, erreurs imprévues -> INTERNAL_ERROR', () => {
  const logged = []
  const router = createRequestRouter({
    core: { handle: () => { throw new Error('boom') } },
    modules: { handle: () => ({ ok: true, from: 'modules' }) },
    log: (message) => logged.push(message),
  })
  assert.deepEqual(router.route({ id: 1, op: 'crm.find' }), { ok: true, from: 'modules' })
  assert.deepEqual(router.route({ id: 2, op: 'get_slot' }), INTERNAL_ERROR)
  assert.match(logged[0], /request 2 failed: Error: boom/)
  assert.equal(isBackgroundOperation('get_slot'), false)
  assert.equal(isBackgroundOperation(7), false)
  const silent = createRequestRouter({ core: { handle: () => { throw 'raw' } }, modules: { handle: () => ({}) } })
  assert.deepEqual(silent.route({ op: 'x' }), INTERNAL_ERROR)
})

test('cadrage : réponse par ligne, id null pour une ligne illisible', async () => {
  assert.deepEqual(answerLine('{"id":3,"op":"x"}', () => ({ ok: true })), { id: 3, response: { ok: true } })
  assert.deepEqual(answerLine('{"op":"x"}', () => ({ ok: true })), { id: null, response: { ok: true } })
  assert.deepEqual(answerLine('null', () => ({ ok: true })).id, null)
  const input = new PassThrough()
  const written = []
  const done = serveLines(input, (text) => written.push(text), (request) => ({ ok: true, echo: request.id }))
  input.end('{"id":1}\n\n{"id":2}\n')
  await done
  assert.deepEqual(written.map((line) => JSON.parse(line).response.echo), [1, 2])
})

test('startPlatform : répertoire par défaut .data et modules injectés', async () => {
  const cwd = process.cwd()
  const dir = temporaryDirectory()
  process.chdir(dir)
  try {
    const input = new PassThrough()
    const output = new PassThrough()
    let text = ''
    output.on('data', (chunk) => { text += chunk })
    const echo = { id: 'echo', createModule: () => ({ id: 'echo', handlers: { 'echo.say': (args) => ({ ok: true, ...args }) }, snapshot: () => ({}) }) }
    const running = startPlatform({ env: {}, input, output, errors: new PassThrough(), modules: [echo] })
    input.end('{"id":1,"op":"echo.say","args":{"x":1}}\n')
    await running
    const lines = text.trim().split('\n').map((line) => JSON.parse(line))
    assert.deepEqual(lines[1], { id: 1, response: { ok: true, x: 1 } })
    assert.ok(fs.existsSync(path.join(dir, '.data', 'core')))
  } finally {
    process.chdir(cwd)
  }
})
