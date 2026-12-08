import { DynamicModule, Global, Module } from '@nestjs/common'
import { CLOCK, PlatformClock } from './clock'
import { Outbox } from './outbox'
import { PrismaService } from './prisma.service'
import { Scheduler } from './scheduler'
import { TestControlsController } from './test-controls.controller'

@Global()
@Module({})
export class PlatformModule {
  static register(): DynamicModule {
    return {
      module: PlatformModule,
      controllers: process.env.BENCH_TEST_MODE === '1' ? [TestControlsController] : [],
      providers: [{ provide: CLOCK, useClass: PlatformClock }, Scheduler, Outbox, PrismaService],
      exports: [CLOCK, Scheduler, Outbox, PrismaService],
    }
  }
}
