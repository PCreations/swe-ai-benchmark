// Unitaires : plan des places, migration, tableau d'occupation, file (P11, P12).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { consecutiveSeats, firstFittingBlock, sortedSeats } from '../../../src/core/domain/seating/seat-map.mjs'
import { compareMigrationOrder, computeSeatAssignment } from '../../../src/core/domain/seating/seat-migration.mjs'
import { blockFor, occupyBoard } from '../../../src/core/domain/admission/occupancy-board.mjs'
import { fitOnBoard } from '../../../src/core/domain/admission/fit.mjs'
import { clearQueue, dequeueBooking, enqueueBooking, queuePosition, queuedBookingIds } from '../../../src/core/domain/queue/waitlist.mjs'
import { createSlotRecord } from '../../../src/core/domain/catalog/slot.mjs'
import { compareOrdinal } from '../../../src/core/shared/ordinal-order.mjs'

test('premier bloc consécutif de plus petit premier numéro', () => {
  assert.deepEqual(firstFittingBlock([1, 3, 4, 6, 7, 8], 2), [3, 4])
  assert.deepEqual(firstFittingBlock([1, 3, 4, 6, 7, 8], 3), [6, 7, 8])
  assert.equal(firstFittingBlock([1, 3, 5], 2), null)
  assert.equal(firstFittingBlock([], 1), null)
  assert.deepEqual(firstFittingBlock([2], 1), [2])
  assert.deepEqual(consecutiveSeats(5, 3), [5, 6, 7])
  assert.deepEqual(sortedSeats([10, 2, 1]), [1, 2, 10])
})

test('migration : seats décroissant puis booking_id ordinal UTF-16', () => {
  const bookings = [
    { bookingId: 'b', seats: 1 },
    { bookingId: 'B', seats: 1 },
    { bookingId: 'a', seats: 2 },
    { bookingId: 'é', seats: 1 },
  ]
  assert.deepEqual(computeSeatAssignment(bookings), [
    { bookingId: 'a', seatNumbers: [1, 2] },
    { bookingId: 'B', seatNumbers: [3] },
    { bookingId: 'b', seatNumbers: [4] },
    { bookingId: 'é', seatNumbers: [5] },
  ])
  assert.deepEqual(computeSeatAssignment([...bookings].reverse()), computeSeatAssignment(bookings))
  assert.ok(compareMigrationOrder({ bookingId: 'z', seats: 3 }, { bookingId: 'a', seats: 1 }) < 0)
  assert.equal(compareOrdinal('😀', '￿'), -1)
  assert.equal(compareOrdinal('x', 'x'), 0)
})

test('tableau d\'occupation : non numéroté et numéroté', () => {
  const plain = { numbered: false, available: 2, freeSeats: [] }
  assert.deepEqual(blockFor(plain, 2), [])
  assert.equal(blockFor(plain, 3), null)
  assert.deepEqual(fitOnBoard(plain, 1), { fits: true, block: null })
  occupyBoard(plain, 2, [])
  assert.deepEqual(fitOnBoard(plain, 1), { fits: false, block: null })
  const numbered = { numbered: true, available: 3, freeSeats: [1, 3, 4] }
  assert.deepEqual(fitOnBoard(numbered, 2), { fits: true, block: [3, 4] })
  occupyBoard(numbered, 2, [3, 4])
  assert.deepEqual([numbered.available, numbered.freeSeats], [1, [1]])
})

test('file d\'attente : queue, retrait, rang', () => {
  const slot = createSlotRecord({ slotId: 's', capacity: 1, startsAt: '2047-01-01T00:00:00Z' })
  for (const id of ['a', 'b', 'c']) enqueueBooking(slot, id)
  assert.equal(queuePosition(slot, 'c'), 3)
  dequeueBooking(slot, 'b')
  dequeueBooking(slot, 'zz')
  assert.deepEqual(queuedBookingIds(slot), ['a', 'c'])
  assert.equal(queuePosition(slot, 'b'), 0)
  clearQueue(slot)
  assert.deepEqual(queuedBookingIds(slot), [])
})
