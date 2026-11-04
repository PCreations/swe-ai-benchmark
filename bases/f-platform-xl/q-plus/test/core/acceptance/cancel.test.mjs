// Acceptation : cancel (P1.R6, P8.R3, P9.R3, P9.R4, P11.R5, P12.R1).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { addSlot, book, createStudio, LEA, INES, MAX, STAFF } from '../support/core-harness.mjs'

test('cancel total promeut la tête de file et rembourse au palier 100 % (exemple api.md)', () => {
  const h = createStudio()
  h.send('set_timezone', { timezone: 'Europe/Paris' })
  h.send('set_tier', { member_id: MAX, tier: 'gold' })
  h.send('top_up', { member_id: MAX, amount_cents: 5000 })
  addSlot(h, 'ex-A1', { price: 1500 })
  book(h, 'ex-r01', LEA, 'ex-A1')
  book(h, 'ex-r02', MAX, 'ex-A1')
  book(h, 'ex-r03', INES, 'ex-A1')
  h.setClock('2047-01-15T09:00:00Z')
  assert.deepEqual(h.send('cancel', { booking_id: 'ex-r02' }, { actor: STAFF }), {
    ok: true, booking_id: 'ex-r02', status: 'cancelled', promoted: ['ex-r03'],
    refunded_cents: 1125, refund: { credits_cents: 1125, card_cents: 0 }, refund_rate_bp: 10000,
  })
  assert.equal(h.send('get_wallet', { member_id: MAX }).balance_cents, 5000)
  const promoted = h.send('get_booking', { booking_id: 'ex-r03' })
  assert.deepEqual([promoted.status, promoted.amount_cents, promoted.paid_card_cents], ['confirmed', 1500, 1500])
  assert.equal('position' in promoted, false)
})

test('cancel partiel sur créneau numéroté (exemple api.md)', () => {
  const h = createStudio()
  h.send('set_tier', { member_id: LEA, tier: 'silver' })
  h.send('top_up', { member_id: LEA, amount_cents: 3650 })
  addSlot(h, 'ex-A2', { capacity: 4, startsAt: '2047-03-10T17:00:00Z', price: 2400 })
  book(h, 'ex-r04', LEA, 'ex-A2', 2)
  book(h, 'ex-r05', INES, 'ex-A2')
  book(h, 'ex-r06', MAX, 'ex-A2')
  h.send('add_member', { member_id: 'ex-zoe', role: 'member' })
  book(h, 'ex-r07', 'ex-zoe', 'ex-A2')
  h.send('number_seats', { slot_id: 'ex-A2' })
  h.setClock('2047-02-02T09:05:00Z')
  assert.deepEqual(h.send('cancel', { booking_id: 'ex-r04', seats: 1 }, { actor: STAFF }), {
    ok: true, booking_id: 'ex-r04', status: 'confirmed', seats: 1, promoted: ['ex-r07'],
    refunded_cents: 2160, refund: { credits_cents: 1825, card_cents: 335 }, refund_rate_bp: 10000, seat_numbers: [1],
  })
  assert.deepEqual(h.send('get_booking', { booking_id: 'ex-r07' }).seat_numbers, [2])
  const kept = h.send('get_booking', { booking_id: 'ex-r04' })
  assert.deepEqual([kept.amount_cents, kept.paid_credits_cents, kept.paid_card_cents], [2160, 1825, 335])
})

test('cancel : paiement par carte remboursé à la carte (exemple api.md)', () => {
  const h = createStudio()
  addSlot(h, 's', { price: 1000 })
  book(h, 'ex-r16', LEA, 's')
  assert.deepEqual(h.send('cancel', { booking_id: 'ex-r16' }), {
    ok: true, booking_id: 'ex-r16', status: 'cancelled', promoted: [],
    refunded_cents: 1000, refund: { credits_cents: 0, card_cents: 1000 }, refund_rate_bp: 10000,
  })
})

test('cancel : NOT_FOUND, FORBIDDEN, ALREADY_CANCELLED puis INVALID_ARGUMENT (T70-15)', () => {
  const h = createStudio()
  addSlot(h, 's', { capacity: 3 })
  book(h, 'b1', LEA, 's', 2)
  assert.deepEqual(h.send('cancel', { booking_id: 'ex-inconnu', seats: 1 }), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(h.send('cancel', { booking_id: 'b1', seats: 9 }, { actor: INES }), { ok: false, error: 'FORBIDDEN' })
  for (const seats of [0, 3, -1, 1.5, 'x']) assert.deepEqual(h.send('cancel', { booking_id: 'b1', seats }), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.equal(h.send('cancel', { booking_id: 'b1', seats: 2 }, { actor: LEA }).status, 'cancelled')
  assert.deepEqual(h.send('cancel', { booking_id: 'b1', seats: 9 }), { ok: false, error: 'ALREADY_CANCELLED' })
})

test('cancel : annulation partielle d\'une réservation waiting -> INVALID_ARGUMENT ; totale permise sans promotion', () => {
  const h = createStudio()
  addSlot(h, 's', { capacity: 2 })
  book(h, 'b1', LEA, 's', 2)
  book(h, 'b2', INES, 's', 2)
  book(h, 'b3', MAX, 's', 1)
  assert.deepEqual(h.send('cancel', { booking_id: 'b2', seats: 1 }), { ok: false, error: 'INVALID_ARGUMENT' })
  const response = h.send('cancel', { booking_id: 'b2', seats: 2 })
  assert.deepEqual([response.status, response.promoted, response.refunded_cents, response.refund_rate_bp], ['cancelled', [], 0, 10000])
  assert.deepEqual(h.send('get_slot', { slot_id: 's' }).waiting, ['b3'])
  assert.equal(h.send('get_booking', { booking_id: 'b3' }).position, 1)
})

test('cancel : paliers 100 / 50 / 0 % en heure murale (P9.R3)', () => {
  const h = createStudio()
  h.send('set_timezone', { timezone: 'Europe/Paris' })
  addSlot(h, 's', { capacity: 3, startsAt: '2047-01-20T17:00:00Z', price: 1001 })
  book(h, 'b1', LEA, 's')
  book(h, 'b2', INES, 's')
  book(h, 'b3', MAX, 's')
  h.setClock('2047-01-18T16:59:59Z')
  assert.equal(h.send('cancel', { booking_id: 'b1' }).refund_rate_bp, 10000)
  h.setClock('2047-01-18T17:00:00Z')
  assert.deepEqual(h.send('cancel', { booking_id: 'b2' }).refunded_cents, 500)
  h.setClock('2047-01-19T17:00:00Z')
  const late = h.send('cancel', { booking_id: 'b3' })
  assert.deepEqual([late.refund_rate_bp, late.refunded_cents], [0, 0])
  const kept = h.send('get_booking', { booking_id: 'b3' })
  assert.deepEqual([kept.status, kept.amount_cents, kept.paid_card_cents], ['cancelled', 1001, 1001])
  assert.equal(h.send('get_booking', { booking_id: 'b2' }).amount_cents, 501)
})

test('cancel partiel : remboursement au prorata, un seul arrondi, crédits au prorata (P9.R4)', () => {
  const h = createStudio()
  addSlot(h, 's', { capacity: 3, startsAt: '2047-01-20T17:00:00Z', price: 1000 })
  h.send('top_up', { member_id: LEA, amount_cents: 1000 })
  book(h, 'b1', LEA, 's', 3)
  h.setClock('2047-01-18T17:00:00Z')
  const response = h.send('cancel', { booking_id: 'b1', seats: 1 })
  assert.deepEqual([response.refunded_cents, response.refund, response.seats], [500, { credits_cents: 166, card_cents: 334 }, 2])
  assert.equal('seat_numbers' in response, false)
  const kept = h.send('get_booking', { booking_id: 'b1' })
  assert.deepEqual([kept.amount_cents, kept.paid_credits_cents, kept.paid_card_cents, kept.seats], [2500, 834, 1666, 2])
  assert.equal(h.send('get_wallet', { member_id: LEA }).balance_cents, 166)
})

test('libération tardive (at >= starts_at) : aucune promotion, la file reste (P12.R1, N-02)', () => {
  const h = createStudio()
  addSlot(h, 's', { capacity: 1 })
  book(h, 'b1', LEA, 's')
  book(h, 'b2', INES, 's')
  h.setClock('2047-01-20T17:00:00Z')
  assert.deepEqual(h.send('cancel', { booking_id: 'b1' }).promoted, [])
  const slot = h.send('get_slot', { slot_id: 's' })
  assert.deepEqual([slot.booked, slot.waiting], [0, ['b2']])
})

test('promotion premier-qui-tient : les réservations sautées gardent leur rang (P12.R1)', () => {
  const h = createStudio()
  h.send('add_member', { member_id: 'zoe', role: 'member' })
  addSlot(h, 's', { capacity: 3 })
  book(h, 'b1', LEA, 's', 2)
  book(h, 'b2', MAX, 's', 1)
  book(h, 'w1', INES, 's', 3)
  book(h, 'w2', 'zoe', 's', 1)
  book(h, 'w3', 'ex-paul', 's', 1)
  assert.deepEqual(h.send('cancel', { booking_id: 'b1' }).promoted, ['w2', 'w3'])
  assert.deepEqual(h.send('get_slot', { slot_id: 's' }).waiting, ['w1'])
  assert.deepEqual(h.send('cancel', { booking_id: 'b2' }).promoted, [])
  assert.deepEqual(h.send('cancel', { booking_id: 'w2' }).promoted, [])
  assert.deepEqual(h.send('cancel', { booking_id: 'w3' }).promoted, ['w1'])
})
