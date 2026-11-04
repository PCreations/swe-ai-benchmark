// Acceptation : create_slot, get_slot, set_price, create_recurring, list_occurrences, add_exception.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { addSlot, book, createStudio, LEA, INES, OWNER, STAFF } from '../support/core-harness.mjs'

test('create_slot crée un créneau (exemple api.md) ; slot_id déjà pris -> ALREADY_EXISTS', () => {
  const h = createStudio()
  const args = { slot_id: 'ex-A1', capacity: 2, starts_at: '2047-01-20T17:00:00Z' }
  assert.deepEqual(h.send('create_slot', args, { actor: STAFF }), { ok: true, slot_id: 'ex-A1' })
  assert.deepEqual(h.send('create_slot', { ...args, capacity: 1 }, { actor: STAFF }), { ok: false, error: 'ALREADY_EXISTS' })
})

test('create_slot : arguments invalides -> INVALID_ARGUMENT, contrôlés avant ALREADY_EXISTS (T70-01, N-04)', () => {
  const h = createStudio()
  addSlot(h, 'ex-A1')
  const invalid = [
    { slot_id: 'ex-inconnu', capacity: 1, starts_at: 'ex-inconnu' },
    { slot_id: '', capacity: 1, starts_at: '2047-01-20T17:00:00Z' },
    { slot_id: 'ex-A1', capacity: 0, starts_at: '2047-01-20T17:00:00Z' },
    { slot_id: 'ex-A1', capacity: 10001, starts_at: '2047-01-20T17:00:00Z' },
    { slot_id: 'ex-A1', capacity: 1.5, starts_at: '2047-01-20T17:00:00Z' },
    { slot_id: 'ex-A1', capacity: '2', starts_at: '2047-01-20T17:00:00Z' },
    { slot_id: 'ex-A1', capacity: 1, starts_at: '2047-01-20T17:00:00' },
    { slot_id: 'ex-A1', capacity: 1, starts_at: '2047-02-30T17:00:00Z' },
  ]
  for (const args of invalid) assert.deepEqual(h.send('create_slot', args), { ok: false, error: 'INVALID_ARGUMENT' }, JSON.stringify(args))
  assert.equal(h.send('create_slot', { slot_id: 'big', capacity: 10000, starts_at: '2047-01-20T17:00:00Z' }).ok, true)
})

test('create_slot : un member est refusé FORBIDDEN', () => {
  const h = createStudio()
  assert.deepEqual(h.send('create_slot', { slot_id: 's', capacity: 1, starts_at: '2047-01-20T17:00:00Z' }, { actor: LEA }), {
    ok: false,
    error: 'FORBIDDEN',
  })
})

test('get_slot : vue complète, heure locale de Paris (exemple api.md)', () => {
  const h = createStudio()
  h.send('set_timezone', { timezone: 'Europe/Paris' })
  addSlot(h, 'ex-A1')
  book(h, 'ex-r01', LEA, 'ex-A1')
  book(h, 'ex-r02', 'ex-max', 'ex-A1')
  book(h, 'ex-r03', INES, 'ex-A1')
  assert.deepEqual(h.send('get_slot', { slot_id: 'ex-A1' }, { actor: STAFF }), {
    ok: true,
    slot_id: 'ex-A1',
    capacity: 2,
    starts_at: '2047-01-20T17:00:00Z',
    booked: 2,
    available: 0,
    waiting: ['ex-r03'],
    local_starts_at: '2047-01-20T18:00:00+01:00',
    numbered: false,
  })
  assert.deepEqual(h.send('get_slot', { slot_id: 'ex-inconnu' }), { ok: false, error: 'NOT_FOUND' })
  assert.equal(h.send('get_slot', { slot_id: 'ex-A1' }, { actor: LEA }).ok, true)
})

test("get_slot : heure d'été de Paris (+02:00) et fuseau UTC par défaut", () => {
  const h = createStudio()
  addSlot(h, 'ex-A7', { startsAt: '2047-04-20T17:00:00Z' })
  assert.equal(h.send('get_slot', { slot_id: 'ex-A7' }).local_starts_at, '2047-04-20T17:00:00+00:00')
  h.send('set_timezone', { timezone: 'Europe/Paris' })
  assert.equal(h.send('get_slot', { slot_id: 'ex-A7' }).local_starts_at, '2047-04-20T19:00:00+02:00')
  assert.equal(h.send('get_slot', { slot_id: 'ex-A7' }).starts_at, '2047-04-20T17:00:00Z')
})

test('set_price : NOT_FOUND puis INVALID_ARGUMENT (exemple api.md, T70-12)', () => {
  const h = createStudio()
  addSlot(h, 'ex-A1')
  assert.deepEqual(h.send('set_price', { slot_id: 'ex-A1', price_cents: 1500 }), { ok: true, slot_id: 'ex-A1', price_cents: 1500 })
  assert.deepEqual(h.send('set_price', { slot_id: 'ex-inconnu', price_cents: 900 }), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(h.send('set_price', { slot_id: 'ex-inconnu', price_cents: -1 }), { ok: false, error: 'NOT_FOUND' })
  for (const price of [-1, 100_000_001, 1.5, '10']) {
    assert.deepEqual(h.send('set_price', { slot_id: 'ex-A1', price_cents: price }), { ok: false, error: 'INVALID_ARGUMENT' })
  }
  assert.equal(h.send('set_price', { slot_id: 'ex-A1', price_cents: 0 }).ok, true)
  assert.deepEqual(h.send('set_price', { slot_id: 'ex-A1', price_cents: 5 }, { actor: STAFF }), { ok: false, error: 'FORBIDDEN' })
})

const YOGA = { series_id: 'ex-yoga', weekday: 3, start_time: '18:30', capacity: 3, from_date: '2047-02-01', until_date: '2047-03-31' }
const YOGA_SLOTS = [
  'ex-yoga@2047-02-06', 'ex-yoga@2047-02-13', 'ex-yoga@2047-02-20', 'ex-yoga@2047-02-27',
  'ex-yoga@2047-03-06', 'ex-yoga@2047-03-13', 'ex-yoga@2047-03-20', 'ex-yoga@2047-03-27',
]

test('create_recurring et list_occurrences (exemples api.md)', () => {
  const h = createStudio()
  h.send('set_timezone', { timezone: 'Europe/Paris' })
  assert.deepEqual(h.send('create_recurring', YOGA, { actor: STAFF }), { ok: true, series_id: 'ex-yoga', slot_ids: YOGA_SLOTS })
  assert.deepEqual(h.send('list_occurrences', { series_id: 'ex-yoga' }, { actor: LEA }), { ok: true, series_id: 'ex-yoga', slot_ids: YOGA_SLOTS })
  assert.equal(h.send('get_slot', { slot_id: 'ex-yoga@2047-02-06' }).starts_at, '2047-02-06T17:30:00Z')
  assert.equal(h.send('get_slot', { slot_id: 'ex-yoga@2047-03-27' }).starts_at, '2047-03-27T17:30:00Z')
  assert.deepEqual(h.send('list_occurrences', { series_id: 'ex-inconnu' }), { ok: false, error: 'NOT_FOUND' })
})

test('create_recurring : arguments invalides -> INVALID_ARGUMENT (T70-08, N-01, N-04)', () => {
  const h = createStudio()
  const invalid = [
    { ...YOGA, start_time: 'ex-inconnu', from_date: 'ex-inconnu', until_date: 'ex-inconnu' },
    { ...YOGA, series_id: '' },
    { ...YOGA, weekday: 0 },
    { ...YOGA, weekday: 8 },
    { ...YOGA, start_time: '24:00' },
    { ...YOGA, start_time: '9:30' },
    { ...YOGA, capacity: 0 },
    { ...YOGA, from_date: '2047-02-30' },
    { ...YOGA, from_date: '2047-04-01' },
    { ...YOGA, from_date: '2047-01-01', until_date: '2048-01-02' },
    { ...YOGA, from_date: '2047-02-07', until_date: '2047-02-11' },
  ]
  for (const args of invalid) assert.deepEqual(h.send('create_recurring', args), { ok: false, error: 'INVALID_ARGUMENT' }, JSON.stringify(args))
  assert.equal(h.send('create_recurring', { ...YOGA, from_date: '2047-01-01', until_date: '2048-01-01' }).ok, true)
})

test('create_recurring : série ou occurrence déjà prise -> ALREADY_EXISTS, tout ou rien (T70-07)', () => {
  const h = createStudio()
  assert.equal(h.send('create_recurring', YOGA).ok, true)
  assert.deepEqual(h.send('create_recurring', { ...YOGA, weekday: 4 }), { ok: false, error: 'ALREADY_EXISTS' })
  addSlot(h, 'pilates@2047-02-15')
  const pilates = { ...YOGA, series_id: 'pilates', weekday: 5 }
  assert.deepEqual(h.send('create_recurring', pilates), { ok: false, error: 'ALREADY_EXISTS' })
  assert.deepEqual(h.send('get_slot', { slot_id: 'pilates@2047-02-08' }), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(h.send('list_occurrences', { series_id: 'pilates' }), { ok: false, error: 'NOT_FOUND' })
})

test('create_recurring : heure murale gardée de part et d\'autre du changement d\'heure (Q01)', () => {
  const h = createStudio()
  h.send('set_timezone', { timezone: 'Europe/Paris' })
  const args = { series_id: 'night', weekday: 7, start_time: '02:30', capacity: 1, from_date: '2031-03-23', until_date: '2031-11-02' }
  assert.equal(h.send('create_recurring', args).ok, true)
  assert.equal(h.send('get_slot', { slot_id: 'night@2031-03-23' }).starts_at, '2031-03-23T01:30:00Z')
  assert.equal(h.send('get_slot', { slot_id: 'night@2031-03-30' }).starts_at, '2031-03-30T01:30:00Z')
  assert.equal(h.send('get_slot', { slot_id: 'night@2031-03-30' }).local_starts_at, '2031-03-30T03:30:00+02:00')
  assert.equal(h.send('get_slot', { slot_id: 'night@2031-10-26' }).starts_at, '2031-10-26T00:30:00Z')
  assert.equal(h.send('get_slot', { slot_id: 'night@2031-11-02' }).starts_at, '2031-11-02T01:30:00Z')
})

test('add_exception retire une occurrence et annule ses réservations (exemple api.md)', () => {
  const h = createStudio()
  h.setClock('2047-01-13T09:00:00Z')
  h.send('create_recurring', YOGA)
  h.send('top_up', { member_id: LEA, amount_cents: 700 })
  h.send('set_price', { slot_id: 'ex-yoga@2047-02-13', price_cents: 1000 })
  book(h, 'ex-r21', LEA, 'ex-yoga@2047-02-13')
  const response = h.send('add_exception', { series_id: 'ex-yoga', date: '2047-02-13' }, { actor: STAFF })
  assert.deepEqual(response, { ok: true, series_id: 'ex-yoga', date: '2047-02-13', cancelled: ['ex-r21'] })
  assert.deepEqual(h.send('get_slot', { slot_id: 'ex-yoga@2047-02-13' }), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(book(h, 'ex-r22', LEA, 'ex-yoga@2047-02-13'), { ok: false, error: 'NOT_FOUND' })
  assert.equal(h.send('list_occurrences', { series_id: 'ex-yoga' }).slot_ids.length, 7)
  const booking = h.send('get_booking', { booking_id: 'ex-r21' })
  assert.deepEqual([booking.status, booking.amount_cents, booking.paid_credits_cents, booking.paid_card_cents], ['cancelled', 0, 0, 0])
  assert.equal(h.send('get_wallet', { member_id: LEA }).balance_cents, 700)
})

test('add_exception : date non courante ou série inconnue -> NOT_FOUND (exemple api.md)', () => {
  const h = createStudio()
  h.send('create_recurring', YOGA)
  assert.deepEqual(h.send('add_exception', { series_id: 'ex-inconnu', date: 'ex-inconnu' }), { ok: false, error: 'NOT_FOUND' })
  for (const date of ['2047-02-14', '2047-04-03', 'demain']) {
    assert.deepEqual(h.send('add_exception', { series_id: 'ex-yoga', date }), { ok: false, error: 'NOT_FOUND' })
  }
  assert.equal(h.send('add_exception', { series_id: 'ex-yoga', date: '2047-02-20' }).ok, true)
  assert.deepEqual(h.send('add_exception', { series_id: 'ex-yoga', date: '2047-02-20' }), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(h.send('add_exception', { series_id: 'ex-yoga', date: '2047-02-27' }, { actor: LEA }), { ok: false, error: 'FORBIDDEN' })
})

test('add_exception : remboursement intégral, quel que soit le palier, et waiting sans remboursement (P5.R2, T70-09)', () => {
  const h = createStudio()
  h.send('create_recurring', { ...YOGA, capacity: 1 })
  const slot = 'ex-yoga@2047-02-06'
  h.send('set_price', { slot_id: slot, price_cents: 1000 })
  h.send('top_up', { member_id: LEA, amount_cents: 400 })
  h.setClock('2047-02-06T12:00:00Z')
  book(h, 'b1', LEA, slot)
  book(h, 'b2', INES, slot)
  const response = h.send('add_exception', { series_id: 'ex-yoga', date: '2047-02-06' })
  assert.deepEqual(response.cancelled, ['b1', 'b2'])
  assert.equal(h.send('get_wallet', { member_id: LEA }).balance_cents, 400)
  assert.equal(h.send('get_booking', { booking_id: 'b2' }).status, 'cancelled')
  assert.deepEqual(h.send('cancel', { booking_id: 'b1' }), { ok: false, error: 'ALREADY_CANCELLED' })
  assert.deepEqual(h.core.checkConsistency(), [])
  assert.equal(h.send('create_slot', { slot_id: slot, capacity: 2, starts_at: '2047-02-07T10:00:00Z' }, { actor: OWNER }).ok, true)
})
