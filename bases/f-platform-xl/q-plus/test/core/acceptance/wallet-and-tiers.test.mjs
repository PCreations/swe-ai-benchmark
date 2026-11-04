// Acceptation : set_tier, top_up, get_wallet (P7.R2, P8.R1).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createStudio, LEA, INES, STAFF } from '../support/core-harness.mjs'

test('set_tier (exemple api.md) ; NOT_FOUND avant INVALID_ARGUMENT (T70-13)', () => {
  const h = createStudio()
  assert.deepEqual(h.send('set_tier', { member_id: LEA, tier: 'silver' }), { ok: true, member_id: LEA, tier: 'silver' })
  assert.deepEqual(h.send('set_tier', { member_id: 'ex-inconnu', tier: 'ex-inconnu' }), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(h.send('set_tier', { member_id: LEA, tier: 'platinum' }), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.deepEqual(h.send('set_tier', { member_id: LEA, tier: 'gold' }, { actor: STAFF }), { ok: false, error: 'FORBIDDEN' })
})

test('top_up crédite le portefeuille (exemple api.md)', () => {
  const h = createStudio()
  assert.deepEqual(h.send('top_up', { member_id: LEA, amount_cents: 5000 }, { actor: STAFF }), { ok: true, member_id: LEA, balance_cents: 5000 })
  assert.deepEqual(h.send('top_up', { member_id: LEA, amount_cents: 1 }, { actor: STAFF }), { ok: true, member_id: LEA, balance_cents: 5001 })
  assert.deepEqual(h.send('top_up', { member_id: LEA, amount_cents: 1 }, { actor: LEA }), { ok: false, error: 'FORBIDDEN' })
})

test('top_up : INVALID_ARGUMENT avant NOT_FOUND (T70-14, N-04)', () => {
  const h = createStudio()
  assert.deepEqual(h.send('top_up', { member_id: 'ex-inconnu', amount_cents: 700 }), { ok: false, error: 'NOT_FOUND' })
  for (const amount of [0, 100_000_001, 2.5, '700', undefined]) {
    assert.deepEqual(h.send('top_up', { member_id: 'ex-inconnu', amount_cents: amount }), { ok: false, error: 'INVALID_ARGUMENT' })
  }
  assert.equal(h.send('top_up', { member_id: LEA, amount_cents: 100_000_000 }).balance_cents, 100_000_000)
})

test('get_wallet : member pour lui-même seulement, FORBIDDEN avant NOT_FOUND (exemple api.md)', () => {
  const h = createStudio()
  h.send('top_up', { member_id: LEA, amount_cents: 5000 })
  assert.deepEqual(h.send('get_wallet', { member_id: LEA }, { actor: LEA }), { ok: true, member_id: LEA, balance_cents: 5000 })
  assert.deepEqual(h.send('get_wallet', { member_id: INES }, { actor: INES }), { ok: true, member_id: INES, balance_cents: 0 })
  assert.deepEqual(h.send('get_wallet', { member_id: INES }, { actor: LEA }), { ok: false, error: 'FORBIDDEN' })
  assert.deepEqual(h.send('get_wallet', { member_id: 'ex-inconnu' }, { actor: LEA }), { ok: false, error: 'FORBIDDEN' })
  assert.deepEqual(h.send('get_wallet', { member_id: 'ex-inconnu' }, { actor: STAFF }), { ok: false, error: 'NOT_FOUND' })
})

test('les portefeuilles sont propres à chaque locataire (P3.R3)', () => {
  const h = createStudio()
  h.raw({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args: { tenant_id: 'ex-annexe', owner_id: 'ex-olga' } })
  h.send('add_member', { member_id: LEA, role: 'member' }, { tenant: 'ex-annexe' })
  h.send('top_up', { member_id: LEA, amount_cents: 300 })
  assert.equal(h.send('get_wallet', { member_id: LEA }, { tenant: 'ex-annexe' }).balance_cents, 0)
  assert.deepEqual(h.send('get_wallet', { member_id: INES }, { tenant: 'ex-annexe' }), { ok: false, error: 'NOT_FOUND' })
})
