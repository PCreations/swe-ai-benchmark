// Acceptation : number_seats (P11), correctif BUG-P12, mark_no_show et suspension (P10).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { addSlot, book, createStudio, LEA, INES, MAX, STAFF } from '../support/core-harness.mjs'

test('number_seats : affectation seats décroissant puis booking_id croissant (exemple api.md)', () => {
  const h = createStudio()
  h.send('add_member', { member_id: 'ex-zoe', role: 'member' })
  addSlot(h, 'ex-A2', { capacity: 4, startsAt: '2047-03-10T17:00:00Z' })
  book(h, 'ex-r06', MAX, 'ex-A2')
  book(h, 'ex-r05', INES, 'ex-A2')
  book(h, 'ex-r04', LEA, 'ex-A2', 2)
  book(h, 'ex-r07', 'ex-zoe', 'ex-A2')
  h.setClock('2047-01-03T10:09:00Z')
  assert.deepEqual(h.send('number_seats', { slot_id: 'ex-A2' }), {
    ok: true,
    slot_id: 'ex-A2',
    assignments: [
      { booking_id: 'ex-r04', seat_numbers: [1, 2] },
      { booking_id: 'ex-r05', seat_numbers: [3] },
      { booking_id: 'ex-r06', seat_numbers: [4] },
    ],
  })
  const slot = h.send('get_slot', { slot_id: 'ex-A2' })
  assert.deepEqual([slot.numbered, slot.free_seats, slot.waiting], [true, [], ['ex-r07']])
  assert.equal('seat_numbers' in h.send('get_booking', { booking_id: 'ex-r07' }), false)
})

test('number_seats : créneau vide, puis réservation au premier bloc libre (exemple api.md)', () => {
  const h = createStudio()
  addSlot(h, 'ex-A4', { capacity: 3, startsAt: '2047-04-15T17:00:00Z' })
  h.setClock('2047-02-06T09:00:00Z')
  assert.deepEqual(h.send('number_seats', { slot_id: 'ex-A4' }), { ok: true, slot_id: 'ex-A4', assignments: [] })
  assert.deepEqual(book(h, 'ex-r15', LEA, 'ex-A4').seat_numbers, [1])
  assert.deepEqual(h.send('get_slot', { slot_id: 'ex-A4' }).free_seats, [2, 3])
})

test('number_seats : NOT_FOUND, ALREADY_EXISTS, SLOT_CLOSED, rôle admin', () => {
  const h = createStudio()
  addSlot(h, 's')
  assert.deepEqual(h.send('number_seats', { slot_id: 'ex-inconnu' }), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(h.send('number_seats', { slot_id: 's' }, { actor: STAFF }), { ok: false, error: 'FORBIDDEN' })
  assert.equal(h.send('number_seats', { slot_id: 's' }).ok, true)
  assert.deepEqual(h.send('number_seats', { slot_id: 's' }), { ok: false, error: 'ALREADY_EXISTS' })
  addSlot(h, 't')
  h.setClock('2047-01-20T17:00:00Z')
  assert.deepEqual(h.send('number_seats', { slot_id: 't' }), { ok: false, error: 'SLOT_CLOSED' })
})

test('créneau numéroté : une demande sans bloc consécutif attend même si available >= seats (P11.R3)', () => {
  const h = createStudio()
  addSlot(h, 's', { capacity: 3 })
  book(h, 'a', LEA, 's')
  book(h, 'b', INES, 's')
  book(h, 'c', MAX, 's')
  h.send('number_seats', { slot_id: 's' })
  h.send('cancel', { booking_id: 'b' })
  h.send('cancel', { booking_id: 'a' })
  assert.deepEqual(h.send('get_slot', { slot_id: 's' }).free_seats, [1, 2])
  h.send('cancel', { booking_id: 'c' })
  h.send('add_member', { member_id: 'zoe', role: 'member' })
  book(h, 'd', 'zoe', 's', 1)
  assert.deepEqual(h.send('get_booking', { booking_id: 'd' }).seat_numbers, [1])
  const pair = book(h, 'e', LEA, 's', 2)
  assert.deepEqual(pair.seat_numbers, [2, 3])
})

test('BUG-P12 : toutes les places libres comptent pour la promotion (scénario de reproduction)', () => {
  const h = createStudio()
  h.send('add_member', { member_id: 'x4m', role: 'member' })
  addSlot(h, 'n4', { capacity: 4 })
  h.send('number_seats', { slot_id: 'n4' })
  assert.deepEqual(book(h, 'x1', LEA, 'n4', 1).seat_numbers, [1])
  assert.deepEqual(book(h, 'x2', INES, 'n4', 2).seat_numbers, [2, 3])
  assert.deepEqual(book(h, 'x3', MAX, 'n4', 1).seat_numbers, [4])
  assert.equal(book(h, 'x4', 'x4m', 'n4', 2).status, 'waiting')
  assert.deepEqual(h.send('cancel', { booking_id: 'x1' }).promoted, [])
  const partial = h.send('cancel', { booking_id: 'x2', seats: 1 })
  assert.deepEqual([partial.promoted, partial.seat_numbers], [[], [2]])
  assert.deepEqual(h.send('cancel', { booking_id: 'x3' }).promoted, ['x4'])
  assert.deepEqual(h.send('get_booking', { booking_id: 'x4' }).seat_numbers, [3, 4])
  assert.deepEqual(h.core.checkConsistency(), [])
})

test('mark_no_show : absences sur 30 jours et suspension (exemples api.md)', () => {
  const h = createStudio()
  for (const [id, day] of [['ex-n1', '05'], ['ex-n2', '07'], ['ex-n3', '10']]) {
    addSlot(h, `slot-${id}`, { startsAt: `2047-01-${day}T18:00:00Z` })
    book(h, id, MAX, `slot-${id}`)
  }
  addSlot(h, 'ex-A7', { startsAt: '2047-04-20T17:00:00Z' })
  h.setClock('2047-01-08T08:00:00Z')
  assert.deepEqual(h.send('mark_no_show', { booking_id: 'ex-n1' }, { actor: STAFF }), {
    ok: true, booking_id: 'ex-n1', member_id: MAX, absences_30d: 1, suspended_until: null,
  })
  h.send('mark_no_show', { booking_id: 'ex-n2' }, { actor: STAFF })
  h.setClock('2047-01-12T08:00:00Z')
  assert.deepEqual(h.send('mark_no_show', { booking_id: 'ex-n3' }, { actor: STAFF }), {
    ok: true, booking_id: 'ex-n3', member_id: MAX, absences_30d: 3, suspended_until: '2047-01-19T08:00:00Z',
  })
  h.setClock('2047-01-12T08:01:00Z')
  assert.deepEqual(book(h, 'ex-r17', MAX, 'ex-A7'), { ok: false, error: 'SUSPENDED' })
  h.setClock('2047-01-19T08:00:00Z')
  assert.deepEqual(book(h, 'ex-r17', MAX, 'ex-A7'), { ok: false, error: 'SUSPENDED' })
  assert.equal(book(h, 'ex-r18', MAX, 'ex-A7').status, 'confirmed')
  const absent = h.send('get_booking', { booking_id: 'ex-n1' })
  assert.deepEqual([absent.status, absent.no_show], ['confirmed', true])
})

test('mark_no_show : NOT_FOUND, statut, créneau pas commencé, ALREADY_EXISTS', () => {
  const h = createStudio()
  addSlot(h, 's', { capacity: 1 })
  book(h, 'b1', LEA, 's')
  book(h, 'b2', INES, 's')
  assert.deepEqual(h.send('mark_no_show', { booking_id: 'ex-inconnu' }), { ok: false, error: 'NOT_FOUND' })
  assert.deepEqual(h.send('mark_no_show', { booking_id: 'b2' }), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.deepEqual(h.send('mark_no_show', { booking_id: 'b1' }), { ok: false, error: 'INVALID_ARGUMENT' })
  assert.deepEqual(h.send('mark_no_show', { booking_id: 'b1' }, { actor: LEA }), { ok: false, error: 'FORBIDDEN' })
  h.setClock('2047-01-20T17:00:00Z')
  assert.equal(h.send('mark_no_show', { booking_id: 'b1' }).absences_30d, 1)
  assert.deepEqual(h.send('mark_no_show', { booking_id: 'b1' }), { ok: false, error: 'ALREADY_EXISTS' })
  assert.equal(h.send('cancel', { booking_id: 'b1' }).refund_rate_bp, 0)
})

test('mark_no_show : fenêtre ]T - 30 j, T] et suspension prolongée par le maximum (P10.R2)', () => {
  const h = createStudio()
  h.setClock('2046-12-01T00:00:00Z')
  const starts = ['2047-01-01T10:00:00Z', '2047-01-31T10:00:00Z', '2047-01-31T10:00:01Z', '2047-02-01T10:00:00Z']
  starts.forEach((startsAt, index) => {
    addSlot(h, `s${index}`, { startsAt })
    book(h, `b${index}`, LEA, `s${index}`)
  })
  h.setClock('2047-03-01T00:00:00Z')
  assert.equal(h.send('mark_no_show', { booking_id: 'b0' }).absences_30d, 1)
  assert.equal(h.send('mark_no_show', { booking_id: 'b1' }).absences_30d, 1)
  const third = h.send('mark_no_show', { booking_id: 'b2' })
  assert.deepEqual([third.absences_30d, third.suspended_until], [2, null])
  const fourth = h.send('mark_no_show', { booking_id: 'b3' })
  assert.deepEqual([fourth.absences_30d, fourth.suspended_until], [3, '2047-03-08T00:00:00Z'])
})
