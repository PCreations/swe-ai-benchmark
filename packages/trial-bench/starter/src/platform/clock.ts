import { Injectable } from '@nestjs/common'

export const CLOCK = Symbol('CLOCK')

export interface Clock {
  now(): Date
}

@Injectable()
export class PlatformClock implements Clock {
  private offsetMs = 0

  now(): Date {
    return new Date(Date.now() + this.offsetMs)
  }

  setNow(instant: Date): void {
    this.offsetMs = instant.getTime() - Date.now()
  }

  advance(ms: number): void {
    this.offsetMs += ms
  }
}
