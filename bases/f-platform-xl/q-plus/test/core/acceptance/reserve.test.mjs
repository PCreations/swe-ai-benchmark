// Acceptation : reserve et get_booking (P1.R2, P1.R4, P2, P4.R3, P4.R4, P6, P7.R3, P8.R2, P10.R3, P11.R3).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { addSlot, book, createStudio, LEA, INES, MAX, STAFF } from '../support/core-harness.mjs'

/** Studio de l'exemple : Léa silver avec 5000 crédits, ex-A1 à 1500 par place. */
function exampleStudio() {
  const h = createStudio()
  h.send('set_timezone', { timezone: 'Europe/Paris' })
  h.send('set_tier', { member_id: LEA, tier: 'silver' })
  h.send('set_tier', { member_id: MAX, tier: 'gold' })
  h.send('top_up', { member_id: LEA, amount_cents: 5000 })
  h.send('top_up', { member_id: MAX, amount_cents: 5000 })
  addSlot(h, 'ex-A1', { price: 1500 })
  h.setClock('2047-01-03T10:00:00Z')
  return h
}

test('reserve confirme et paie en crédits (exemple api.md)', () => {
  const h = exampleStudio()
  assert.deepEqual(book(h, 'ex-r01', LEA, 'ex-A1'), {
    ok: true, no_show: false, booking_id: 'ex-r01', member_id: LEA, slot_id: 'ex-A1', status: 'confirmed',
    amount_cents: 1350, paid_credits_cents: 1350, paid_card_cents: 0, seats: 1,
  })
  assert.equal(h.send('get_wallet', { member_id: LEA }).balance_cents, 3650)
})

test('reserve met en file quand le créneau est plein (exemple api.md) ; get_booking rend la position', () => {
  const h = exampleStudio()
  book(h, 'ex-r01', LEA, 'ex-A1')
  book(h, 'ex-r02', MAX, 'ex-A1')
  const waiting = { ok: true, no_show: false, booking_id: 'ex-r03', member_id: INES, slot_id: 'ex-A1', status: 'waiting', seats: 1, position: 1 }
  assert.deepEqual(book(h, 'ex-r03', INES, 'ex-A1'), waiting)
  assert.deepEqual(h.send('get_booking', { booking_id: 'ex-r03' }, { actor: STAFF }), waiting)
  assert.deepEqual(h.send('get_booking', { booking_id: 'ex-r01' }, { actor: STAFF }), {
    ok: true, no_show: false, booking_id: 'ex-r01', member_id: LEA, slot_id: 'ex-A1', status: 'confirmed',
    amount_cents: 1350, paid_credits_cents: 1350, paid_card_cents: 0, seats: 1,
  })
  assert.deepEqual(h.send('get_booking', { booking_id: 'ex-r20' }), { ok: false, error: 'NOT_FOUND' })
})

test('reserve : idempotence, réponse mémorisée rejouée telle quelle, erreurs comprises (P1.R4, T70-03)', () => {
  const h = exampleStudio()
  const first = book(h, 'ex-r01', LEA, 'ex-A1')
  h.send('set_price', { slot_id: 'ex-A1', price_cents: 9 })
  assert.deepEqual(book(h, 'ex-r01', INES, 'other'), first)
  assert.deepEqual(book(h, 'ex-r09', LEA, 'nope'), { ok: false, error: 'NOT_FOUND' })
  addSlot(h, 'nope')
  assert.deepEqual(book(h, 'ex-r09', LEA, 'nope'), { ok: false, error: 'NOT_FOUND' })
  assert.equal(h.send('get_wallet', { member_id: LEA }).balance_cents, 3650)
})

test('reserve : FORBIDDEN jamais mémorisé, member pour lui-même seulement (P4.R3, P4.R4)', () => {
  const h = exampleStudio()
  assert.deepEqual(h.send('reserve', { request_id: 'k', member_id: INES, slot_id: 'ex-A1' }, { actor: LEA }), { ok: false, error: 'FORBIDDEN' })
  assert.equal(h.send('reserve', { request_id: 'k', member_id: LEA, slot_id: 'ex-A1' }, { actor: LEA }).status, 'confirmed')
  assert.deepEqual(h.send('reserve', { request_id: 'k', member_id: INES, slot_id: 'ex-A1' }, { actor: LEA }), { ok: false, error: 'FORBIDDEN' })
})

test('reserve : ordre des contrôles NOT_FOUND, NOT_FOUND membre, SLOT_CLOSED, INVALID_ARGUMENT, GROUP_TOO_LARGE, ALREADY_BOOKED', () => {
  const h = exampleStudio()
  assert.deepEqual(book(h, 'a1', 'ghost', 'missing'), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(book(h, 'a2', 'ghost', 'ex-A1'), { ok: false, error: 'NOT_FOUND' })
  h.setClock('2047-01-20T17:00:00Z')
  assert.deepEqual(book(h, 'a3', LEA, 'ex-A1', 0), { ok: false, error: 'SLOT_CLOSED' })
  h.setClock('2047-01-03T10:00:00Z')
  assert.deepEqual(book(h, 'a4', LEA, 'ex-A1', 0), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.deepEqual(book(h, 'a5', LEA, 'ex-A1', 1.5), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.deepEqual(book(h, 'a6', LEA, 'ex-A1', 3), { ok: false, error: 'GROUP_TOO_LARGE' })
  assert.equal(book(h, 'a7', LEA, 'ex-A1', 2).status, 'confirmed')
  assert.deepEqual(book(h, 'a8', LEA, 'ex-A1'), { ok: false, error: 'ALREADY_BOOKED' })
  book(h, 'a9', INES, 'ex-A1')
  assert.deepEqual(book(h, 'a10', INES, 'ex-A1'), { ok: false, error: 'ALREADY_BOOKED' })
})

test('reserve : request_id absent ou vide -> INVALID_ARGUMENT', () => {
  const h = exampleStudio()
  assert.deepEqual(h.send('reserve', { member_id: LEA, slot_id: 'ex-A1' }), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.deepEqual(h.send('reserve', { request_id: '', member_id: LEA, slot_id: 'ex-A1' }), { ok: false, error: 'INVALID_ARGUMENT' })
})

test('reserve : un groupe tient tout ou rien, et une demande qui tient passe devant la file (P11.R3)', () => {
  const h = createStudio()
  addSlot(h, 's', { capacity: 3 })
  book(h, 'g1', LEA, 's', 2)
  assert.equal(book(h, 'g2', INES, 's', 2).status, 'waiting')
  assert.equal(book(h, 'g3', MAX, 's', 1).status, 'confirmed')
  const slot = h.send('get_slot', { slot_id: 's' })
  assert.deepEqual([slot.booked, slot.available, slot.waiting], [3, 0, ['g2']])
})

test('reserve : montant avec remise sur le brut total, arrondi demi vers le haut (P7.R3)', () => {
  const h = createStudio()
  addSlot(h, 's', { capacity: 10, price: 333 })
  h.send('set_tier', { member_id: LEA, tier: 'gold' })
  h.send('set_tier', { member_id: INES, tier: 'silver' })
  assert.equal(book(h, 'b1', LEA, 's', 3).amount_cents, 749)
  assert.equal(book(h, 'b2', INES, 's', 5).amount_cents, 1498)
  assert.equal(book(h, 'b3', MAX, 's', 2).amount_cents, 666)
})

test('reserve : paiement partiel en crédits, le reste par carte (P8.R2)', () => {
  const h = createStudio()
  addSlot(h, 'ex-A4', { capacity: 3, price: 1500 })
  h.send('set_tier', { member_id: LEA, tier: 'silver' })
  h.send('top_up', { member_id: LEA, amount_cents: 1200 })
  const response = book(h, 'ex-r15', LEA, 'ex-A4')
  assert.deepEqual([response.amount_cents, response.paid_credits_cents, response.paid_card_cents], [1350, 1200, 150])
  assert.equal(h.send('get_wallet', { member_id: LEA }).balance_cents, 0)
})

test('get_booking : member pour ses propres réservations, NOT_FOUND avant FORBIDDEN', () => {
  const h = exampleStudio()
  book(h, 'ex-r01', LEA, 'ex-A1')
  assert.equal(h.send('get_booking', { booking_id: 'ex-r01' }, { actor: LEA }).ok, true)
  assert.deepEqual(h.send('get_booking', { booking_id: 'ex-r01' }, { actor: INES }), { ok: false, error: 'FORBIDDEN' })
  assert.deepEqual(h.send('get_booking', { booking_id: 'zz' }, { actor: INES }), { ok: false, error: 'NOT_FOUND' })
})

test('isolation : créneaux, réservations et idempotence propres à chaque locataire (P3.R3)', () => {
  const h = exampleStudio()
  book(h, 'ex-r01', LEA, 'ex-A1')
  h.raw({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args: { tenant_id: 'ex-annexe', owner_id: 'ex-olga' } })
  const annexe = { tenant: 'ex-annexe' }
  assert.deepEqual(h.send('get_booking', { booking_id: 'ex-r01' }, annexe), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(h.send('get_slot', { slot_id: 'ex-A1' }, annexe), { ok: false, error: 'NOT_FOUND' })
  h.send('add_member', { member_id: LEA, role: 'member' }, annexe)
  h.send('create_slot', { slot_id: 'ex-A1', capacity: 1, starts_at: '2047-05-01T10:00:00Z' }, annexe)
  assert.equal(h.send('reserve', { request_id: 'ex-r01', member_id: LEA, slot_id: 'ex-A1' }, annexe).amount_cents, 0)
})
