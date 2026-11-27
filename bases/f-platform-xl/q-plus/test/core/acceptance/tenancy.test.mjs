// Acceptation : create_tenant, add_member, set_timezone, enveloppe (P1.R8, P3, P4, P9.R1).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createHarness, createStudio, OWNER, STAFF, LEA, STUDIO } from '../support/core-harness.mjs'

test('create_tenant crée un locataire (exemple api.md)', () => {
  const h = createHarness()
  const response = h.raw({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args: { tenant_id: 'ex-studio', owner_id: 'ex-olga' } })
  assert.deepEqual(response, { ok: true, tenant_id: 'ex-studio' })
})

test('create_tenant : tenant_id déjà pris -> ALREADY_EXISTS, même avec tenant et actor', () => {
  const h = createStudio()
  h.raw({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args: { tenant_id: 'ex-inconnu', owner_id: 'x' } })
  const response = h.send('create_tenant', { tenant_id: 'ex-inconnu', owner_id: 'ex-inconnu' })
  assert.deepEqual(response, { ok: false, error: 'ALREADY_EXISTS' })
})

test("create_tenant : 'default' existe implicitement", () => {
  const h = createHarness()
  assert.deepEqual(h.raw({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args: { tenant_id: 'default', owner_id: 'o' } }), {
    ok: false,
    error: 'ALREADY_EXISTS',
  })
})

test('create_tenant : arguments absents, vides ou non chaînes -> INVALID_ARGUMENT avant ALREADY_EXISTS', () => {
  const h = createStudio()
  for (const args of [{}, { tenant_id: '', owner_id: 'o' }, { tenant_id: STUDIO, owner_id: 3 }, { tenant_id: 7, owner_id: 'o' }]) {
    assert.deepEqual(h.raw({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args }), { ok: false, error: 'INVALID_ARGUMENT' })
  }
})

test('add_member crée le membre puis remplace son rôle (exemple api.md)', () => {
  const h = createStudio()
  assert.deepEqual(h.send('add_member', { member_id: 'ex-paul', role: 'staff' }), { ok: true, member_id: 'ex-paul', role: 'staff' })
  assert.deepEqual(h.send('add_member', { member_id: 'ex-paul', role: 'member' }), { ok: true, member_id: 'ex-paul', role: 'member' })
  assert.deepEqual(h.send('create_slot', { slot_id: 's', capacity: 1, starts_at: '2047-02-01T10:00:00Z' }, { actor: STAFF }), {
    ok: false,
    error: 'FORBIDDEN',
  })
})

test('add_member : rôle invalide -> INVALID_ARGUMENT (exemple api.md)', () => {
  const h = createStudio()
  h.raw({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args: { tenant_id: 'ex-annexe', owner_id: OWNER } })
  const response = h.send('add_member', { member_id: 'ex-inconnu', role: 'ex-inconnu' }, { tenant: 'ex-annexe' })
  assert.deepEqual(response, { ok: false, error: 'INVALID_ARGUMENT' })
  assert.deepEqual(h.send('add_member', { member_id: '', role: 'staff' }), { ok: false, error: 'INVALID_ARGUMENT' })
})

test('add_member : le propriétaire reste admin (T70-05)', () => {
  const h = createStudio()
  assert.deepEqual(h.send('add_member', { member_id: OWNER, role: 'member' }), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.equal(h.send('set_timezone', { timezone: 'UTC' }).ok, true)
})

test('add_member : réservé aux admins, contrôle d\'acteur avant les arguments', () => {
  const h = createStudio()
  assert.deepEqual(h.send('add_member', { member_id: 'x', role: 'bogus' }, { actor: STAFF }), { ok: false, error: 'FORBIDDEN' })
  assert.deepEqual(h.send('add_member', { member_id: 'x', role: 'staff' }, { actor: LEA }), { ok: false, error: 'FORBIDDEN' })
})

test('enveloppe : tenant inconnu -> NOT_FOUND avant l\'acteur ; acteur absent ou étranger -> FORBIDDEN', () => {
  const h = createStudio()
  assert.deepEqual(h.send('get_slot', { slot_id: 'x' }, { tenant: 'nope' }), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(h.send('get_slot', { slot_id: 'x' }, { actor: undefined }), { ok: false, error: 'FORBIDDEN' })
  assert.deepEqual(h.send('get_slot', { slot_id: 'x' }, { actor: 'stranger' }), { ok: false, error: 'FORBIDDEN' })
})

test("enveloppe : tenant absent vaut 'default', qui n'a aucun membre", () => {
  const h = createStudio()
  const response = h.raw({ op: 'get_slot', at: '2047-01-02T09:00:00Z', actor: OWNER, args: { slot_id: 'x' } })
  assert.deepEqual(response, { ok: false, error: 'FORBIDDEN' })
})

test('opération inconnue -> INVALID_ARGUMENT avant tout autre contrôle, sans écriture (P1.R8)', () => {
  const h = createHarness()
  for (const op of ['frobnicate', 'create_reservation', undefined, 42]) {
    assert.deepEqual(h.raw({ op, tenant: 'nope', at: '2048-02-03T09:02:00Z', args: {} }), { ok: false, error: 'INVALID_ARGUMENT' })
  }
  assert.equal(h.dirtyCount, 0)
})

test('instant at invalide -> INVALID_ARGUMENT', () => {
  const h = createStudio()
  assert.deepEqual(h.send('get_slot', { slot_id: 'x' }, { at: 'hier' }), { ok: false, error: 'INVALID_ARGUMENT' })
})

test('set_timezone fixe le fuseau du site (exemple api.md)', () => {
  const h = createStudio()
  assert.deepEqual(h.send('set_timezone', { timezone: 'Europe/Paris' }), { ok: true, tenant_id: 'ex-studio', timezone: 'Europe/Paris' })
  assert.deepEqual(h.send('set_timezone', { timezone: 'ex-inconnu' }), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.deepEqual(h.send('set_timezone', { timezone: 'europe/paris' }), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.deepEqual(h.send('set_timezone', { timezone: 'UTC' }, { actor: STAFF }), { ok: false, error: 'FORBIDDEN' })
})

test('les opérations de lecture ne marquent pas l\'état modifié', () => {
  const h = createStudio()
  const before = h.dirtyCount
  h.send('get_slot', { slot_id: 'x' })
  h.send('get_wallet', { member_id: LEA })
  assert.equal(h.dirtyCount, before)
  h.send('top_up', { member_id: LEA, amount_cents: 1 })
  assert.equal(h.dirtyCount, before + 1)
})
