// `report`: one JSON document, read back from the database only (never from process memory).
import { OVERLAY } from './english.js'
import { planSteps, type Manifest } from './plan.js'
import { lit, rows } from './util.js'

interface SessionRow {
  step: number
  scope: string
  kind: string
  turn: number
  cost_item: string
  status: string
  price_usd: number | null
  price_basis: string
  num_turns: number | null
  duration_ms: number
  tracker_reads: Record<string, number>
  model: string
  effort: string | null
  served_models: string[]
  skill_calls: unknown[]
  skills_arm: boolean
  workflow_status: Record<string, string>
}

const sum = (xs: readonly (number | null)[]): number => xs.reduce<number>((a, x) => a + (x ?? 0), 0)
const round = (x: number): number => Math.round(x * 1e6) / 1e6

export function buildReport(db: string, m: Manifest): unknown {
  const plans = planSteps(m.path)
  const trajectories = rows<{ trajectory_id: string; arm: string; repetition: number; status: string; pairing_key: string }>(
    db,
    `SELECT trajectory_id, arm, repetition, status, pairing_key FROM sf_trajectories WHERE manifest_id = ${lit(m.id)} ORDER BY repetition, arm`,
  )
  const out = trajectories.map((t) => {
    const id = lit(t.trajectory_id)
    const steps = rows<{ step: number; key: string; step_type: string; period: number; revision: number; final_commit: string; tickets: number; acceptance: string; fix_turns: number; acceptance_green: boolean; repo_stats: Record<string, number>; closed_at: string }>(
      db,
      `SELECT step, key, step_type, period, revision, final_commit, tickets, acceptance, fix_turns, acceptance_green, repo_stats, closed_at FROM sf_steps WHERE trajectory_id = ${id} ORDER BY step`,
    )
    const sessions = rows<SessionRow>(db, `SELECT step, scope, kind, turn, cost_item, status, price_usd, price_basis, num_turns, duration_ms, tracker_reads, model, effort, served_models, skill_calls, skills_arm, workflow_status FROM sf_sessions WHERE trajectory_id = ${id} ORDER BY step, started_at`)
    const backlogs = rows<{ step: number; valid: boolean; fallback_reason: string | null; foreign_changes: string[]; tickets: { title: string; origin: string }[] }>(
      db,
      `SELECT step, valid, fallback_reason, foreign_changes, tickets FROM sf_backlogs WHERE trajectory_id = ${id} AND scope = 'trajectory'`,
    )
    const measures = rows<{ step: number; clause: string; channel: string; passed: boolean }>(db, `SELECT step, clause, channel, passed FROM sf_measures WHERE trajectory_id = ${id} ORDER BY step`)
    const incidents = rows<{ step: number; clause: string; drawn: boolean; emitted: boolean; emitted_step: number | null; suppressed_reason: string | null; channel: string; draw: number; incident_id: string }>(
      db,
      `SELECT step, clause, drawn, emitted, emitted_step, suppressed_reason, channel, draw, incident_id FROM sf_incidents WHERE trajectory_id = ${id} ORDER BY step, clause`,
    )
    const qa = rows<{ step: number; explored_step: number; session_status: string; report_found: boolean; service_restarts: number; report_bytes: number }>(
      db,
      `SELECT step, explored_step, session_status, report_found, service_restarts, length(report) AS report_bytes FROM sf_qa WHERE trajectory_id = ${id}`,
    )
    const probes = rows<{ step: number; kind: string; status: string; fix_turns: number; price_usd: number | null; initial_red: string[]; final_red: string[]; detail: unknown }>(
      db,
      `SELECT step, kind, status, fix_turns, price_usd, initial_red, final_red, detail FROM sf_probes WHERE trajectory_id = ${id} ORDER BY step, kind`,
    )
    const questions = rows<{ step: number; asker_scope: string; asker_kind: string; asker_turn: number; status: string; discarded: boolean; price_usd: number | null }>(
      db,
      `SELECT step, asker_scope, asker_kind, asker_turn, status, discarded, price_usd FROM sf_po_questions WHERE trajectory_id = ${id} ORDER BY id`,
    )
    const measureRuns = rows<{ step: number; label: string; status: string; duration_ms: number | null; http_source: string | null; ui_clauses: number | null; scheduled_at: string; finished_at: string | null; attempts: number }>(
      db,
      `SELECT step, label, status, duration_ms, http_source, ui_clauses, scheduled_at, finished_at, attempts FROM sf_measure_runs WHERE trajectory_id = ${id} ORDER BY step, label`,
    )
    const controls = rows<{ step: number; scope: string; turn: number; ui_impl: string; reds: number; duration_ms: number }>(
      db,
      `SELECT step, scope, turn, ui_impl, jsonb_array_length(red) AS reds, duration_ms FROM sf_controls WHERE trajectory_id = ${id} ORDER BY step, scope, turn`,
    )
    // Defect runs: a (clause, channel) failing at consecutive measured steps. A defect closes when the clause passes,
    // or when it is no longer in force. Age: number of steps between appearance and disappearance.
    // Defects are followed over the steps whose measure is available.
    const closedSteps = steps.map((s) => s.step).filter((n) => measureRuns.some((r) => r.step === n && r.label === 'trajectory' && r.status === 'done'))
    const state = new Map<string, number>() // key -> step at which the run opened
    const defects: { clause: string; channel: string; opened_step: number; closed_step: number | null; age_steps: number }[] = []
    const openAges = new Map<number, number[]>()
    for (const s of closedSteps) {
      const here = new Map(measures.filter((x) => x.step === s).map((x) => [`${x.clause}@${x.channel}`, x.passed]))
      for (const [key, opened] of [...state]) {
        if (here.get(key) !== false) {
          const [clause, channel] = key.split('@') as [string, string]
          defects.push({ clause, channel, opened_step: opened, closed_step: s, age_steps: s - opened })
          state.delete(key)
        }
      }
      for (const [key, passed] of here) if (!passed && !state.has(key)) state.set(key, s)
      openAges.set(s, [...state.values()].map((o) => s - o + 1))
    }
    const lastStep = closedSteps[closedSteps.length - 1] ?? 0
    for (const [key, opened] of state) {
      const [clause, channel] = key.split('@') as [string, string]
      defects.push({ clause, channel, opened_step: opened, closed_step: null, age_steps: lastStep - opened + 1 })
    }
    const emittedAt = new Map(rows<{ step: number; emitted_at: string }>(db, `SELECT step, emitted_at FROM sf_tickets WHERE trajectory_id = ${id} AND scope = 'trajectory'`).map((x) => [x.step, x.emitted_at]))
    const perStep = steps.map((s) => {
      const plan = plans[s.step - 1]
      const ss = sessions.filter((x) => x.step === s.step)
      const item = (name: string): number => round(sum(ss.filter((x) => x.cost_item === name).map((x) => x.price_usd)))
      const bl = backlogs.find((x) => x.step === s.step)
      const deliveries = ss.filter((x) => x.scope === 'trajectory' && x.kind === 'delivery')
      const ticketPrices = deliveries.map((d) => ({ ticket: `${s.key}-${String(d.turn)}`, origin: bl?.valid === true ? (bl.tickets[d.turn - 1]?.origin ?? null) : null, price_usd: d.price_usd, status: d.status }))
      // Incident handling cost: delivery sessions whose ticket was motivated by an incident report or the QA report
      // (origin declared by the split). Not separable without a valid split: null.
      const incidentPrice = bl?.valid === true ? round(sum(ticketPrices.filter((p) => p.origin === 'incident' || p.origin === 'qa').map((p) => p.price_usd))) : null
      const ms = measures.filter((x) => x.step === s.step)
      const failing = (ch: string): string[] => ms.filter((x) => x.channel === ch && !x.passed).map((x) => x.clause)
      const http = failing('http')
      const ui = failing('ui')
      const inc = incidents.filter((x) => x.step === s.step)
      const ages = openAges.get(s.step) ?? []
      const reads: Record<string, number> = {}
      for (const x of ss) for (const [k, v] of Object.entries(x.tracker_reads)) reads[k] = (reads[k] ?? 0) + v
      return {
        step: s.step,
        key: s.key,
        type: s.step_type,
        period: s.period,
        revision: s.revision,
        clauses: { added: plan?.added.length ?? null, restored: plan?.restored.length ?? null, leaving: plan?.leaving.length ?? null, in_force: plan?.active.length ?? null, routes_added: plan?.routes_added.length ?? null, routes_removed: plan?.routes_removed.length ?? null },
        price_usd: { split: item('split'), build: item('build'), acceptance: item('acceptance'), incidents: incidentPrice, qa: item('qa'), po: item('po'), probes: item('probes'), total: round(sum(ss.map((x) => x.price_usd))) },
        tickets: {
          count: deliveries.length,
          split: bl === undefined ? 'disabled' : bl.valid ? 'valid' : `fallback (${bl.fallback_reason ?? ''})`,
          split_foreign_changes: bl?.foreign_changes.length ?? 0,
          price_per_ticket_usd: deliveries.length > 0 ? round(sum(deliveries.map((d) => d.price_usd)) / deliveries.length) : null,
          prices: ticketPrices,
        },
        // `mode: none`: the step has no blocking acceptance (a pure screen redesign): its defects only come back
        // through exploratory QA and incidents.
        acceptance: { mode: s.acceptance, fix_turns: s.fix_turns, green: s.acceptance === 'none' ? null : s.acceptance_green },
        // Bench time on the critical path of the step, agent sessions excluded: its blocking (API) controls.
        bench_critical_path_ms: controls.filter((x) => x.step === s.step && x.scope === 'acceptance').reduce((a, x) => a + Number(x.duration_ms), 0),
        // The hidden measure runs apart, in parallel with what follows. `available_at_step`: the first step whose
        // request was emitted after the measure completed (null: not yet, or no later step).
        measure: (() => {
          const run = measureRuns.find((x) => x.step === s.step && x.label === 'trajectory')
          if (run === undefined) return null
          const after = run.finished_at === null ? undefined : steps.find((x) => x.step > s.step && emittedAt.get(x.step) !== undefined && (emittedAt.get(x.step) as string) >= (run.finished_at as string))
          return { status: run.status, duration_ms: run.duration_ms, http_source: run.http_source, ui_clauses_replayed: run.ui_clauses, attempts: run.attempts, available_at_step: after?.step ?? null }
        })(),
        open_defects: { http: http.length, ui: ui.length, any: new Set([...http, ...ui]).size, http_clauses: http, ui_clauses: ui },
        open_defect_age_steps: { mean: ages.length > 0 ? round(sum(ages) / ages.length) : 0, max: ages.length > 0 ? Math.max(...ages) : 0 },
        // Incidents drawn at the measure of THIS step; `emitted_step`: the request that carried it; delay in steps.
        incidents: {
          failing_clauses: inc.length,
          drawn: inc.filter((x) => x.drawn).length,
          emitted: inc.filter((x) => x.emitted).map((x) => ({ id: x.incident_id, clause: x.clause, channel: x.channel, emitted_step: x.emitted_step, delay_steps: x.emitted_step === null ? null : x.emitted_step - x.step })),
          not_emitted: inc.filter((x) => x.drawn && !x.emitted).map((x) => ({ id: x.incident_id, clause: x.clause, reason: x.suppressed_reason ?? 'no request emitted since its measure' })),
        },
        // Questions to the product owner: per asking session (ticket Txx-n for a delivery), answered or not.
        po_questions: (() => {
          const qs = questions.filter((x) => x.step === s.step)
          const count = (f: (x: (typeof qs)[number]) => boolean): number => qs.filter(f).length
          const sessionsAsked = new Map<string, number>()
          for (const x of qs.filter((y) => !y.discarded)) sessionsAsked.set(`${x.asker_scope}/${x.asker_kind}#${String(x.asker_turn)}`, (sessionsAsked.get(`${x.asker_scope}/${x.asker_kind}#${String(x.asker_turn)}`) ?? 0) + 1)
          return { asked: count((x) => !x.discarded), answered: count((x) => !x.discarded && x.status === 'answered'), over_cap: count((x) => !x.discarded && x.status.startsWith('cap')), unavailable: count((x) => !x.discarded && x.status === 'unavailable'), discarded_with_a_replayed_session: count((x) => x.discarded), per_session: Object.fromEntries(sessionsAsked) }
        })(),
        // Manipulation check of a skills arm: was the skill really used, and did its workflow stop on a blocker?
        skills: (() => {
          const xs = ss.filter((x) => x.skills_arm)
          if (xs.length === 0) return null
          const blocked = xs.filter((x) => Object.values(x.workflow_status).includes('blocked'))
          const unused = xs.filter((x) => x.skill_calls.length === 0)
          return { sessions: xs.length, sessions_ending_blocked: blocked.length, sessions_without_skill_call: unused.length, blocked: blocked.map((x) => `${x.kind}#${String(x.turn)}`), without_skill_call: unused.map((x) => `${x.kind}#${String(x.turn)}`) }
        })(),
        qa: qa.find((x) => x.step === s.step) ?? null,
        probes: probes.filter((x) => x.step === s.step).map((x) => {
          const run = measureRuns.find((y) => y.step === s.step && y.label === `probe-${x.kind}`)
          const ui = controls.find((y) => y.step === s.step && y.scope === `measure:probe-${x.kind}`)
          return { ...x, bench_ms: controls.filter((y) => y.step === s.step && y.scope === `probe-${x.kind}`).reduce((a, y) => a + Number(y.duration_ms), 0), ui_measure: run === undefined ? null : { status: run.status, duration_ms: run.duration_ms, ui_red: ui?.reds ?? null } }
        }),
        repository: s.repo_stats,
        tracker_reads: reads,
        sessions: ss.map((x) => ({ scope: x.scope, kind: x.kind, turn: x.turn, cost_item: x.cost_item, status: x.status, model: x.model, effort: x.effort, served_models: x.served_models, skill_calls: x.skill_calls.length, workflow_status: x.workflow_status, price_usd: x.price_usd, price_basis: x.price_basis, num_turns: x.num_turns, duration_ms: x.duration_ms, tracker_reads: x.tracker_reads })),
        controls: controls.filter((x) => x.step === s.step),
        final_commit: s.final_commit,
      }
    })
    const items = ['split', 'build', 'acceptance', 'qa', 'po', 'probes']
    return {
      trajectory_id: t.trajectory_id,
      arm: t.arm,
      repetition: t.repetition,
      pairing_key: t.pairing_key,
      status: t.status,
      closed_steps: steps.length,
      totals_usd: { ...Object.fromEntries(items.map((i) => [i, round(sum(sessions.filter((x) => x.cost_item === i).map((x) => x.price_usd)))])), total: round(sum(sessions.map((x) => x.price_usd))) },
      skills: sessions.some((x) => x.skills_arm) ? { sessions: sessions.filter((x) => x.skills_arm).length, sessions_ending_blocked: sessions.filter((x) => x.skills_arm && Object.values(x.workflow_status).includes('blocked')).length, sessions_without_skill_call: sessions.filter((x) => x.skills_arm && x.skill_calls.length === 0).length } : null,
      po_questions_asked: questions.filter((x) => !x.discarded).length,
      steps: perStep,
      measures_pending: measureRuns.filter((x) => x.status !== 'done').length,
      defects,
      invalid_session_attempts: rows(db, `SELECT step, scope, kind, turn, attempt, error, detail, requested_model, served_models, price_usd FROM sf_invalid_sessions WHERE trajectory_id = ${id} ORDER BY id`),
    }
  })
  return {
    schema: 'no-net.report/1',
    manifest_id: m.id,
    manifest_sha256: m.sha256,
    generated_at: new Date().toISOString(),
    text_overlay: OVERLAY,
    path: plans.slice(0, m.steps).map((p) => ({ step: p.index, key: p.key, type: p.type, period: p.target.period, revision: p.target.revision, added: p.added.length, restored: p.restored.length, leaving: p.leaving.length, in_force: p.active.length, routes_added: p.routes_added.length, routes_removed: p.routes_removed.length })),
    trajectories: out,
  }
}
