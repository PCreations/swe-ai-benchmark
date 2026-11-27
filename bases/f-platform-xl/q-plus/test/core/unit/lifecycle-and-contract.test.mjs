// Unitaires : cycle de vie, schémas d'arguments, contrat déclaré, absences.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { canTransition, IllegalBookingTransitionError, transitionBooking } from '../../../src/core/domain/booking/booking-lifecycle.mjs'
import { acceptsArguments, defineArguments, firstRejectedField, parseArguments } from '../../../src/core/contract/argument-schema.mjs'
import { integerRule, nonEmptyTextRule, optionalRule } from '../../../src/core/contract/argument-rules.mjs'
import { declaredErrors, OPERATION_ERRORS } from '../../../src/core/contract/operation-contract.mjs'
import { OPERATION_NAMES, findOperation } from '../../../src/core/application/operation-catalog.mjs'
import { OPERATION_ROLES, isRoleAllowed } from '../../../src/core/domain/tenancy/permissions.mjs'
import { countAbsencesInWindow, isWithinAbsenceWindow } from '../../../src/core/domain/attendance/absence-window.mjs'
import { applySuspension, isSuspendedAt } from '../../../src/core/domain/attendance/suspension.mjs'
import { createMemberRecord } from '../../../src/core/domain/tenancy/member.mjs'
import { isOperationRefusal, OperationRefusal, refuse } from '../../../src/core/shared/errors.mjs'
import { hasErrorCode } from '../../../src/core/shared/results.mjs'
import { instantToSeconds } from '../../../src/core/time/utc-instant.mjs'

test('cycle de vie : transitions permises et interdites', () => {
  assert.equal(canTransition('waiting', 'confirmed'), true)
  assert.equal(canTransition('confirmed', 'waiting'), false)
  assert.equal(canTransition('bogus', 'cancelled'), false)
  const booking = { bookingId: 'b', status: 'confirmed' }
  transitionBooking(booking, 'cancelled')
  assert.equal(booking.status, 'cancelled')
  assert.throws(() => transitionBooking(booking, 'confirmed'), IllegalBookingTransitionError)
})

test('schéma d\'arguments : champs ordonnés, défauts, refus INVALID_ARGUMENT', () => {
  const schema = defineArguments({ name: ['name', nonEmptyTextRule()], seats: ['seats', optionalRule(integerRule({ min: 1, max: 9 }), 1)] })
  assert.deepEqual(parseArguments({ name: 'x' }, schema), { name: 'x', seats: 1 })
  assert.deepEqual(parseArguments({ name: 'x', seats: 4 }, schema), { name: 'x', seats: 4 })
  assert.equal(firstRejectedField({ name: '', seats: 0 }, schema).name, 'name')
  assert.equal(acceptsArguments({ name: 'x', seats: 10 }, schema), false)
  assert.throws(() => parseArguments({}, schema), (error) => isOperationRefusal(error) && error.code === 'INVALID_ARGUMENT')
})

test('contrat déclaré : chaque opération du catalogue a ses erreurs et ses rôles', () => {
  assert.deepEqual([...OPERATION_NAMES].sort(), Object.keys(OPERATION_ERRORS).sort())
  for (const name of OPERATION_NAMES) {
    if (name !== 'create_tenant') assert.ok(OPERATION_ROLES[name], name)
    assert.ok(findOperation(name))
  }
  assert.deepEqual(declaredErrors('create_tenant'), ['INVALID_ARGUMENT', 'ALREADY_EXISTS'])
  assert.ok(declaredErrors('reserve').includes('SUSPENDED'))
  assert.deepEqual(declaredErrors('nope'), ['INVALID_ARGUMENT', 'NOT_FOUND', 'FORBIDDEN'])
  assert.equal(findOperation('toString'), undefined)
  assert.equal(isRoleAllowed('create_tenant', 'admin'), false)
  assert.equal(isRoleAllowed('get_slot', 'member'), true)
})

test('refus typés et réponses', () => {
  assert.throws(() => refuse('NOT_FOUND'), OperationRefusal)
  assert.equal(isOperationRefusal(new Error('x')), false)
  assert.equal(hasErrorCode({ ok: false, error: 'FORBIDDEN' }, 'FORBIDDEN'), true)
  assert.equal(hasErrorCode({ ok: true }, 'FORBIDDEN'), false)
})

test('absences : fenêtre ]T - 30 j, T] ; suspension max(ancienne, at + 7 j)', () => {
  const t = instantToSeconds('2047-02-01T00:00:00Z')
  assert.equal(isWithinAbsenceWindow(t - 30 * 86400, t), false)
  assert.equal(isWithinAbsenceWindow(t - 30 * 86400 + 1, t), true)
  assert.equal(isWithinAbsenceWindow(t + 1, t), false)
  assert.equal(countAbsencesInWindow([t, t - 1, t + 5, t - 40 * 86400], t), 2)
  const member = createMemberRecord('m', 'member')
  assert.equal(applySuspension(member, 2, t), null)
  assert.equal(applySuspension(member, 3, t), '2047-02-08T00:00:00Z')
  assert.equal(applySuspension(member, 3, t - 86400), '2047-02-08T00:00:00Z')
  assert.equal(isSuspendedAt(member, t + 7 * 86400 - 1), true)
  assert.equal(isSuspendedAt(member, t + 7 * 86400), false)
})
