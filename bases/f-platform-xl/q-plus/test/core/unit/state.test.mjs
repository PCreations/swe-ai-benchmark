// Unitaires : instantané, restauration, invariants, statistiques, persistance du cœur.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createCore } from '../../../src/core/index.mjs'
import { restoreCoreState, snapshotCoreState } from '../../../src/core/state/state-codec.mjs'
import { CorruptCoreStateError } from '../../../src/core/state/state-errors.mjs'
import { createEmptyCoreState } from '../../../src/core/state/core-state.mjs'
import { addSlot, book, createStudio, INES, LEA, MAX } from '../support/core-harness.mjs'

/** Studio peuplé : file, places numérotées, portefeuilles, série, absence. */
function populatedStudio() {
  const h = createStudio()
  h.send('set_timezone', { timezone: 'Europe/Paris' })
  h.send('top_up', { member_id: LEA, amount_cents: 2000 })
  addSlot(h, 'n', { capacity: 3, price: 700 })
  h.send('number_seats', { slot_id: 'n' })
  book(h, 'b1', LEA, 'n', 2)
  book(h, 'b2', INES, 'n', 2)
  book(h, 'b3', MAX, 'n', 1)
  h.send('create_recurring', { series_id: 'y', weekday: 1, start_time: '10:00', capacity: 2, from_date: '2047-02-01', until_date: '2047-02-28' })
  assert.equal(h.send('add_exception', { series_id: 'y', date: '2047-02-11' }).ok, true)
  return h
}

test('un cœur relu depuis son instantané se comporte comme l\'original', () => {
  const original = populatedStudio()
  const copy = createStudio({ initialState: JSON.parse(JSON.stringify(original.core.snapshot())) })
  for (const h of [original, copy]) h.setClock('2047-01-10T10:00:00Z')
  const steps = [
    ['cancel', { booking_id: 'b1', seats: 1 }],
    ['get_slot', { slot_id: 'n' }],
    ['get_booking', { booking_id: 'b2' }],
    ['reserve', { request_id: 'b1', member_id: MAX, slot_id: 'n' }],
    ['list_occurrences', { series_id: 'y' }],
    ['get_wallet', { member_id: LEA }],
  ]
  for (const [op, args] of steps) assert.deepEqual(copy.send(op, args), original.send(op, args), op)
  assert.deepEqual(copy.core.snapshot(), original.core.snapshot())
})

test('le rang de confirmation est global, tous locataires confondus (P1.R3)', () => {
  const h = populatedStudio()
  const state = h.core.snapshot()
  const ranks = Object.values(state.tenants['ex-studio'].bookings).map((booking) => booking.confirmationRank).filter((rank) => rank !== null)
  assert.deepEqual(ranks, [1, 2])
  assert.equal(state.confirmationCount, 2)
})

test('restauration : état vide sans instantané, refus d\'une forme inattendue', () => {
  assert.deepEqual(restoreCoreState(undefined), createEmptyCoreState())
  assert.deepEqual(restoreCoreState(null), createEmptyCoreState())
  for (const bad of [42, { schema: 'v0' }, { schema: 'f-platform-core/1', tenants: {} }, { schema: 'f-platform-core/1', confirmationCount: 0, tenants: [] }]) {
    assert.throws(() => restoreCoreState(bad), CorruptCoreStateError)
  }
  const broken = snapshotCoreState(createEmptyCoreState())
  broken.tenants.default.bookingCount = 'many'
  assert.throws(() => restoreCoreState(broken), /bookingCount is not integer/)
})

test('restauration : refus d\'un état incohérent (invariants)', () => {
  const state = populatedStudio().core.snapshot()
  const studio = state.tenants['ex-studio']
  const corruptions = [
    (s) => { s.bookings.b1.amountCents += 1 },
    (s) => { s.members['ex-lea'].balanceCents = -1 },
    (s) => { s.slots.n.waiting.push('b1') },
    (s) => { s.bookings.b3.seatNumbers = [1] },
    (s) => { s.bookings.b2.memberId = 'ghost' },
    (s) => { s.slots.n.waiting = [] },
    (s) => { delete s.slots.n },
  ]
  for (const corrupt of corruptions) {
    const copy = JSON.parse(JSON.stringify(state))
    corrupt(copy.tenants['ex-studio'])
    assert.throws(() => createCore({ initialState: copy }), CorruptCoreStateError, corrupt.toString())
  }
  assert.ok(studio)
})

test('statistiques de diagnostic', () => {
  const stats = populatedStudio().core.describe()
  assert.deepEqual(stats, { tenants: 2, members: 5, slots: 4, series: 1, bookings: 3, activeBookings: 3, confirmations: 2 })
  assert.deepEqual(createCore().describe().tenants, 1)
})

test('l\'instantané est une copie indépendante', () => {
  const h = populatedStudio()
  const snapshot = h.core.snapshot()
  snapshot.tenants['ex-studio'].members['ex-lea'].balanceCents = 99
  assert.notEqual(h.core.snapshot().tenants['ex-studio'].members['ex-lea'].balanceCents, 99)
  assert.deepEqual(h.core.checkConsistency(), [])
})
