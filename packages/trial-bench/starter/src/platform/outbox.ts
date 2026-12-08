import { Inject, Injectable, Logger } from '@nestjs/common'
import { CLOCK, Clock } from './clock'

export type Channel = 'email' | 'sms'

export interface OutgoingMessage {
  channel: Channel
  to: string
  subject?: string
  body: string
}

export interface SentMessage extends OutgoingMessage {
  sentAt: string
}

@Injectable()
export class Outbox {
  private readonly logger = new Logger(Outbox.name)
  private readonly sent: SentMessage[] = []

  constructor(@Inject(CLOCK) private readonly clock: Clock) {}

  async send(message: OutgoingMessage): Promise<void> {
    const sentMessage = { ...message, sentAt: this.clock.now().toISOString() }
    this.sent.push(sentMessage)
    this.logger.log(`${message.channel} to ${message.to}: ${message.subject ?? message.body.slice(0, 60)}`)
  }

  list(): readonly SentMessage[] {
    return this.sent
  }
}
