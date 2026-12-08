import { describe, expect, it } from 'vitest'
import { PlatformClock } from './clock'

describe('PlatformClock', () => {
  it('moves to a given instant and advances from there', () => {
    const clock = new PlatformClock()
    clock.setNow(new Date('2030-01-15T09:00:00.000Z'))
    clock.advance(60_000)
    expect(Math.abs(clock.now().getTime() - new Date('2030-01-15T09:01:00.000Z').getTime())).toBeLessThan(1000)
  })
})
