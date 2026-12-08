import { Body, Controller, Get, Inject, Post, Query } from '@nestjs/common'
import { CLOCK } from './clock'
import type { PlatformClock } from './clock'
import { Outbox } from './outbox'
import { Scheduler } from './scheduler'

@Controller('api/__test')
export class TestControlsController {
  constructor(
    @Inject(CLOCK) private readonly clock: PlatformClock,
    private readonly scheduler: Scheduler,
    private readonly outbox: Outbox,
  ) {}

  @Get('clock')
  now() {
    return { now: this.clock.now().toISOString() }
  }

  @Post('clock')
  async setNow(@Body() body: { now: string }) {
    this.clock.setNow(new Date(body.now))
    await this.scheduler.runDue()
    return this.now()
  }

  @Post('clock/advance')
  async advance(@Body() body: { minutes: number }) {
    this.clock.advance(body.minutes * 60_000)
    await this.scheduler.runDue()
    return this.now()
  }

  @Post('scheduler/run')
  async run() {
    await this.scheduler.runDue()
    return { ok: true }
  }

  @Get('outbox')
  messages(@Query('to') to?: string) {
    return this.outbox.list().filter((message) => !to || message.to === to)
  }
}
