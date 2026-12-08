import { Inject, Injectable, Logger, OnApplicationBootstrap, OnApplicationShutdown } from '@nestjs/common'
import { CLOCK, Clock } from './clock'

export type ScheduledJob = (now: Date) => Promise<void> | void

@Injectable()
export class Scheduler implements OnApplicationBootstrap, OnApplicationShutdown {
  private readonly logger = new Logger(Scheduler.name)
  private readonly jobs = new Map<string, ScheduledJob>()
  private timer?: NodeJS.Timeout
  private running?: Promise<void>

  constructor(@Inject(CLOCK) private readonly clock: Clock) {}

  register(name: string, job: ScheduledJob): void {
    this.jobs.set(name, job)
  }

  async runDue(): Promise<void> {
    if (this.running) return this.running
    this.running = (async () => {
      for (const [name, job] of this.jobs) {
        try {
          await job(this.clock.now())
        } catch (error) {
          this.logger.error(`Job ${name} failed`, error as Error)
        }
      }
    })().finally(() => (this.running = undefined))
    return this.running
  }

  onApplicationBootstrap(): void {
    const intervalMs = Number(process.env.SCHEDULER_INTERVAL_MS ?? 1000)
    if (intervalMs > 0) this.timer = setInterval(() => void this.runDue(), intervalMs)
  }

  onApplicationShutdown(): void {
    if (this.timer) clearInterval(this.timer)
  }
}
