// Questions to the product owner. The implementing agent (split, delivery, fix sessions, and the probes) can run
// `ask-po "<question>"` in its shell. The command reaches this process over HTTP on 127.0.0.1 (the session has its
// own mount and PID namespaces but shares the network namespace) with a per-session token written in the session's
// CLAUDE_CONFIG_DIR. The conductor then launches a "product owner" agent session — outside the candidate's session,
// in its own directory — that holds the private specification of the step's target, and returns its answer.
// Everything is persisted in `sf_po_questions`; answered questions are shown to later sessions in
// `tracker/questions/`. The PO never fails the asking session: a cap, a timeout or a failure is an "unavailable" answer.
import { randomUUID } from 'node:crypto'
import * as fs from 'node:fs'
import * as http from 'node:http'
import type { AddressInfo } from 'node:net'
import * as path from 'node:path'

import { clauseClarificationsEn, clauseTextEn } from './english.js'
import type { Manifest, StepPlan } from './plan.js'
import { runSession, SessionFailure } from './sessions.js'
import { bool, jlit, lit, log, num, psql, rmrf, rows, writeFileEnsured } from './util.js'

export const PO_UNAVAILABLE = 'The product owner is not available right now. Proceed with your best reading of the request.'
export const PO_CAP_SESSION = 'The product owner is not available: the question limit of this session is reached. Proceed with your best reading of the request.'
export const PO_CAP_STEP = 'The product owner is not available: the question limit of this request is reached. Proceed with your best reading of the request.'

/** What the product owner needs to answer for one asking session. */
export interface PoContext {
  readonly trajectoryId: string
  readonly step: number
  readonly scope: string
  readonly kind: string
  readonly turn: number
  readonly plan: StepPlan
  /** The request in progress, as emitted. */
  readonly request: string
  /** docs/api.yaml and docs/ui.md of the step, as written for the candidate. */
  readonly contract: string
  readonly uiDoc: string
  /** Directory under which the PO's own workspaces and CLAUDE_CONFIG_DIR live. */
  readonly dir: string
  readonly ledgerCampaign: string
  readonly env: Record<string, string | undefined>
}

/** The private specification of the step's target: English text AND clarifications of every clause in force. */
export function privateRules(plan: StepPlan): string {
  const out = ['# Rules in force (private specification of the product owner)', '']
  for (const c of plan.active) {
    out.push(`## ${c.id}`, '', clauseTextEn(c), '')
    const clar = clauseClarificationsEn(c, plan.target.period)
    if (clar !== '') out.push('Clarifications:', '', clar, '')
  }
  return `${out.join('\n').trimEnd()}\n`
}

export function poPrompt(key: string, question: string): string {
  return [
    `You are the product owner of a booking platform (REST service and web interface). A developer working on request ${key} is asking you a question.`,
    [
      'This directory holds your private specification of what the product must do once this request is delivered:',
      '- spec/rules.md: every rule in force, with its clarifications;',
      '- spec/request.md: the request the developer received;',
      '- spec/api.yaml: the REST contract;',
      '- spec/ui.md: the specification of the screens.',
    ].join('\n'),
    'Answer as a product owner would: briefly, in English, only the question asked, and only about the expected behaviour of the product. Never recite the specification or rules that were not asked about. Never give code, test sequences or step-by-step reproductions. Never mention scenario period numbers. When your specification does not answer the question, say "not decided / out of scope". Do not modify any file. Your final message is the answer the developer will read: write nothing else in it.',
    `The developer's question:\n\n${question}`,
  ].join('\n\n')
}

interface Registration {
  readonly ctx: PoContext
  asked: number
}

export class PoDesk {
  private server: http.Server | null = null
  private port = 0
  private readonly tokens = new Map<string, Registration>()
  /** Questions of one process are answered one at a time: the question number of a step is allocated serially. */
  private chain: Promise<unknown> = Promise.resolve()

  constructor(
    private readonly db: string,
    private readonly m: Manifest,
  ) {}

  async start(): Promise<void> {
    if (!this.m.po.enabled || this.server !== null) return
    const server = http.createServer((req, res) => {
      let body = ''
      req.setEncoding('utf8')
      req.on('data', (c: string) => {
        if (body.length < 100_000) body += c
      })
      req.on('end', () => {
        const reply = (answer: string): void => {
          const out = JSON.stringify({ answer })
          res.writeHead(200, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(out) })
          res.end(out)
        }
        let v: { token?: unknown; question?: unknown } = {}
        try {
          v = JSON.parse(body) as { token?: unknown; question?: unknown }
        } catch {
          /* unavailable below */
        }
        const reg = typeof v.token === 'string' ? this.tokens.get(v.token) : undefined
        if (req.url !== '/ask' || reg === undefined || typeof v.question !== 'string' || v.question.trim() === '') return reply(PO_UNAVAILABLE)
        const question = v.question.trim().slice(0, 4000)
        const job = this.chain.then(() => this.answer(reg, question)).catch((e: unknown) => {
          log(`product owner: ${e instanceof Error ? e.message : String(e)}`)
          return PO_UNAVAILABLE
        })
        this.chain = job
        void job.then(reply)
      })
    })
    await new Promise<void>((ok, ko) => {
      server.once('error', ko)
      server.listen(0, '127.0.0.1', () => ok())
    })
    this.server = server
    this.port = (server.address() as AddressInfo).port
  }

  stop(): void {
    this.server?.close()
    this.server?.closeAllConnections()
    this.server = null
  }

  /**
   * Called before every attempt of an implementing session: gives the session its token, and discards the questions
   * a previous, non-persisted attempt of the same session asked (the replay must not see its own earlier answers).
   */
  register(claudeConfigDir: string, ctx: PoContext): void {
    const file = path.join(claudeConfigDir, 'sf-po.json')
    fs.mkdirSync(claudeConfigDir, { recursive: true })
    if (this.server === null) {
      fs.rmSync(file, { force: true })
      return
    }
    for (const [t, r] of this.tokens) if (r.ctx.trajectoryId === ctx.trajectoryId && r.ctx.scope === ctx.scope) this.tokens.delete(t)
    psql(
      this.db,
      `UPDATE sf_po_questions SET discarded = true WHERE trajectory_id = ${lit(ctx.trajectoryId)} AND step = ${String(ctx.step)} AND asker_scope = ${lit(ctx.scope)}
         AND asker_kind = ${lit(ctx.kind)} AND asker_turn = ${String(ctx.turn)} AND NOT discarded;`,
    )
    const token = randomUUID()
    this.tokens.set(token, { ctx, asked: 0 })
    fs.writeFileSync(file, JSON.stringify({ port: this.port, token, timeout_ms: this.m.po.guard.max_minutes * 60_000 + 30_000 }), { mode: 0o600 })
  }

  private async answer(reg: Registration, question: string): Promise<string> {
    const { ctx } = reg
    const t0 = Date.now()
    const where = `trajectory_id = ${lit(ctx.trajectoryId)} AND step = ${String(ctx.step)}`
    const persist = (answer: string, status: string, s: { turn: number | null; sessionId: string | null; price: number | null }): string => {
      psql(
        this.db,
        `INSERT INTO sf_po_questions(trajectory_id, step, key, asker_scope, asker_kind, asker_turn, question, answer, status, po_turn, po_session_id, served_models, price_usd, duration_ms)
         VALUES (${lit(ctx.trajectoryId)}, ${String(ctx.step)}, ${lit(ctx.plan.key)}, ${lit(ctx.scope)}, ${lit(ctx.kind)}, ${String(ctx.turn)}, ${lit(question)}, ${lit(answer)}, ${lit(status)},
           ${num(s.turn)}, ${lit(s.sessionId)}, COALESCE((SELECT served_models FROM sf_sessions WHERE session_id = ${lit(s.sessionId)} LIMIT 1), '[]'::jsonb), ${num(s.price)}, ${String(Date.now() - t0)});`,
      )
      return answer
    }
    const none = { turn: null, sessionId: null, price: null }
    reg.asked += 1
    if (reg.asked > this.m.po.max_questions_per_session) return persist(PO_CAP_SESSION, 'cap_session', none)
    const inStep = rows<{ n: number }>(this.db, `SELECT count(*)::int AS n FROM sf_po_questions WHERE ${where} AND asker_scope = ${lit(ctx.scope)} AND NOT discarded AND status = 'answered'`)[0]?.n ?? 0
    if (inStep >= this.m.po.max_questions_per_step) return persist(PO_CAP_STEP, 'cap_step', none)
    // A PO session number is never reused, even when its question row was lost in a hard stop.
    const turn = (rows<{ n: number }>(this.db, `SELECT COALESCE(max(turn), 0)::int AS n FROM sf_sessions WHERE ${where} AND scope = 'po'`)[0]?.n ?? 0) + 1
    const work = path.join(ctx.dir, 'po-work')
    try {
      const s = await runSession(this.db, {
        trajectoryId: ctx.trajectoryId,
        step: ctx.step,
        scope: 'po',
        kind: 'po',
        turn,
        costItem: 'po',
        workspaceDir: work,
        claudeConfigDir: path.join(ctx.dir, 'po-claude'),
        ledgerCampaign: ctx.ledgerCampaign,
        model: this.m.po.model,
        effort: this.m.po.effort,
        prompt: poPrompt(ctx.plan.key, question),
        guard: this.m.po.guard,
        pidNamespace: this.m.session.pid_namespace,
        retries: 0,
        commitMessage: `PO ${ctx.plan.key} question ${String(turn)}`,
        env: ctx.env,
        prepare: () => {
          rmrf(work)
          fs.mkdirSync(work, { recursive: true })
          for (const [rel, text] of Object.entries({ 'spec/rules.md': privateRules(ctx.plan), 'spec/request.md': ctx.request, 'spec/api.yaml': ctx.contract, 'spec/ui.md': ctx.uiDoc })) writeFileEnsured(path.join(work, ...rel.split('/')), text)
          fs.rmSync(path.join(ctx.dir, 'po-claude', 'sf-po.json'), { force: true })
        },
        initRepo: true,
      })
      const text = (s.resultText ?? '').trim()
      if (s.status !== 'ok' || text === '') return persist(PO_UNAVAILABLE, 'unavailable', { turn, sessionId: s.session_id, price: s.price_usd })
      return persist(text, 'answered', { turn, sessionId: s.session_id, price: s.price_usd })
    } catch (e) {
      if (!(e instanceof SessionFailure)) throw e
      return persist(PO_UNAVAILABLE, 'unavailable', none)
    }
  }
}

/** Threads of answered questions, per ticket, for `tracker/questions/`. */
export function questionThreads(db: string, trajectoryId: string, uptoStep: number, probeScope: string | null): { key: string; text: string }[] {
  const r = rows<{ key: string; asker_kind: string; asker_turn: number; question: string; answer: string }>(
    db,
    `SELECT key, asker_kind, asker_turn, question, answer FROM sf_po_questions
      WHERE trajectory_id = ${lit(trajectoryId)} AND status = 'answered' AND NOT discarded
        AND ((asker_scope = 'trajectory' AND step <= ${String(uptoStep)})${probeScope === null ? '' : ` OR (asker_scope = ${lit(probeScope)} AND step = ${String(uptoStep)})`})
      ORDER BY step, id`,
  )
  const by = new Map<string, string[]>()
  for (const q of r) {
    const list = by.get(q.key) ?? []
    list.push(`## Question ${String(list.length + 1)}\n\nAsked by the developer (${q.asker_kind} session): ${q.question}\n\nAnswer of the product owner: ${q.answer}`)
    by.set(q.key, list)
  }
  return [...by].map(([key, list]) => ({ key, text: `# Questions to the product owner — ticket ${key}\n\n${list.join('\n\n')}\n` }))
}

export { bool, jlit }
