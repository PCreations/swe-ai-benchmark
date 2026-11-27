// Bout en bout : protocole bench.platform/1 en lançant `node candidate.mjs`.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { request, runCandidate, temporaryDirectory } from './support.mjs'

const studio = { tenant: 'ex-studio', actor: 'ex-olga' }

test('ligne de démarrage, une réponse par requête dans l\'ordre, fin à la fermeture de l\'entrée', async () => {
  const lines = await runCandidate(temporaryDirectory(), [
    request('r1', 'create_tenant', { tenant_id: 'ex-studio', owner_id: 'ex-olga' }),
    request('r2', 'frobnicate', {}, studio),
    request('r3', 'warehouse.create_item', {}),
    request('r4', 'create_slot', { slot_id: 's', capacity: 2, starts_at: '2047-02-01T10:00:00Z' }, studio),
  ])
  assert.deepEqual(lines, [
    { ready: true, protocol: 'bench.platform/1' },
    { id: 'r1', response: { ok: true, tenant_id: 'ex-studio' } },
    { id: 'r2', response: { ok: false, error: 'INVALID_ARGUMENT' } },
    { id: 'r3', response: { ok: false, error: 'UNKNOWN_OPERATION' } },
    { id: 'r4', response: { ok: true, slot_id: 's' } },
  ])
})

test('l\'état survit au redémarrage sur le même BENCH_DATA_DIR (journal puis instantané)', async () => {
  const dataDir = temporaryDirectory()
  await runCandidate(dataDir, [
    request(1, 'create_tenant', { tenant_id: 'ex-studio', owner_id: 'ex-olga' }),
    request(2, 'add_member', { member_id: 'lea', role: 'member' }, studio),
    request(3, 'top_up', { member_id: 'lea', amount_cents: 900 }, studio),
  ])
  const journal = fs.readFileSync(path.join(dataDir, 'core', 'journal.ndjson'), 'utf8').trim().split('\n')
  assert.equal(journal.length, 3)
  const second = await runCandidate(dataDir, [request(4, 'top_up', { member_id: 'lea', amount_cents: 100 }, studio)])
  assert.deepEqual(second[1], { id: 4, response: { ok: true, member_id: 'lea', balance_cents: 1000 } })
  assert.ok(fs.existsSync(path.join(dataDir, 'core', 'snapshot.json')))
  const third = await runCandidate(dataDir, [request(5, 'get_wallet', { member_id: 'lea' }, studio)])
  assert.deepEqual(third[1].response, { ok: true, member_id: 'lea', balance_cents: 1000 })
  assert.equal(fs.readFileSync(path.join(dataDir, 'core', 'journal.ndjson'), 'utf8'), '')
})

test('lignes mal formées et lignes vides', async () => {
  const lines = await runCandidate(temporaryDirectory(), ['{oops', '', '[1,2]', JSON.stringify(request(9, 'get_slot', { slot_id: 'x' }))])
  assert.deepEqual(lines.slice(1), [
    { id: null, response: { ok: false, error: 'INVALID_ARGUMENT' } },
    { id: null, response: { ok: false, error: 'INVALID_ARGUMENT' } },
    { id: 9, response: { ok: false, error: 'FORBIDDEN' } },
  ])
})
