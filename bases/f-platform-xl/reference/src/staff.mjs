// Module de fond `staff` (F-PLATFORM-XL) : personnel, créneaux de travail, contraintes, heures
// supplémentaires, planning hebdomadaire. Référence compacte, conforme à modules/staff.md.
const DEFAULT_RULES = { max_weekly_minutes: 2880, min_rest_minutes: 660, max_shift_minutes: 600, overtime_tier1_minutes: 480 }
const BREAK_THRESHOLD = 360, BREAK_MIN = 20

// ---------- validation ----------
class Fail extends Error { constructor(code) { super(code); this.code = code } }
const fail = (code) => { throw new Fail(code) }
const BAD = () => fail('INVALID_ARGUMENT')
const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)
function parse(args, spec) {
  if (!isObj(args)) BAD()
  for (const k of Object.keys(args)) if (!Object.hasOwn(spec, k)) BAD()
  const out = {}
  for (const [k, [fn, req, def]] of Object.entries(spec)) {
    if (!Object.hasOwn(args, k)) { if (req) BAD(); out[k] = def; continue }
    out[k] = fn(args[k])
  }
  return out
}
const ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/
const id = (v) => (typeof v === 'string' && ID_RE.test(v) ? v : BAD())
const nullable = (fn) => (v) => (v === null ? null : fn(v))
const int = (min, max) => (v) => (Number.isInteger(v) && v >= min && v <= max ? v : BAD())
const oneOf = (vals) => (v) => (typeof v === 'string' && vals.includes(v) ? v : BAD())
const bool = (v) => (typeof v === 'boolean' ? v : BAD())
function name(v) {
  if (typeof v !== 'string') BAD()
  const s = v.normalize('NFC').replace(/[\t\n\r ]+/g, ' ').replace(/^ | $/g, '')
  if (/[\u0000-\u001f\u007f]/.test(s)) BAD()
  const n = [...s].length; return n >= 1 && n <= 100 ? s : BAD()
}
const SKILL_RE = /^[a-z0-9-]{1,32}$/
const skill = (v) => (typeof v === 'string' && SKILL_RE.test(v) ? v : BAD())
function skills(v) {
  if (!Array.isArray(v) || v.length > 10) BAD()
  v.forEach(skill)
  return [...new Set(v)].sort(cmp)
}
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0)

// ---------- dates, semaines ISO ----------
const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/
function dayOf(s) {
  const m = typeof s === 'string' && DATE_RE.exec(s); if (!m) return null
  const y = +m[1], mo = +m[2], d = +m[3]
  if (y < 1 || mo < 1 || mo > 12 || d < 1 || d > 31) return null
  const dt = new Date(Date.UTC(2000, mo - 1, d)); dt.setUTCFullYear(y)
  if (dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null
  return Math.floor(dt.getTime() / 86400000)
}
const date = (v) => (dayOf(v) === null ? BAD() : v)
function dateOfDay(d) { const dt = new Date(d * 86400000); return `${String(dt.getUTCFullYear()).padStart(4, '0')}-${String(dt.getUTCMonth() + 1).padStart(2, '0')}-${String(dt.getUTCDate()).padStart(2, '0')}` }
const weekday = (d) => (((d + 3) % 7) + 7) % 7 // 0 = lundi
function weekOf(d) { // 'AAAA-Www' (ISO 8601)
  const th = d - weekday(d) + 3, y = new Date(th * 86400000).getUTCFullYear()
  const jan1 = dayOf(`${String(y).padStart(4, '0')}-01-01`)
  return `${String(y).padStart(4, '0')}-W${String(Math.floor((th - jan1) / 7) + 1).padStart(2, '0')}`
}
const WEEK_RE = /^(\d{4})-W(\d{2})$/
function weekMonday(s) { // lundi de la semaine, ou null
  const m = typeof s === 'string' && WEEK_RE.exec(s); if (!m || +m[1] < 1 || +m[2] < 1) return null
  const j4 = dayOf(`${m[1]}-01-04`); const mon = j4 - weekday(j4) + (+m[2] - 1) * 7
  return weekOf(mon) === s ? mon : null
}
const week = (v) => (weekMonday(v) === null ? BAD() : v)
const HM_RE = /^([01]\d|2[0-3]):([0-5]\d)$/
const hm = (v) => { const m = typeof v === 'string' && HM_RE.exec(v); return m ? +m[1] * 60 + +m[2] : BAD() }
const hmEnd = (v) => (v === '24:00' ? 1440 : hm(v))
const fmtHm = (n) => `${String(Math.floor(n / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`
const local = (abs) => { const d = Math.floor(abs / 1440); return `${dateOfDay(d)}T${fmtHm(abs - d * 1440)}` }
const halfUp = (n, d) => Math.floor((2 * n + d) / (2 * d))

export function createModule(ctx) {
  const st = ctx.state ?? { orgs: {} }
  const org = (o, create) => st.orgs[o] ?? (create ? (st.orgs[o] = { rules: { ...DEFAULT_RULES }, employees: {}, shifts: {} }) : null)
  const rulesOf = (o) => st.orgs[o]?.rules ?? DEFAULT_RULES
  const empOf = (o, e) => st.orgs[o]?.employees[e] ?? fail('NOT_FOUND')

  // un créneau stocké : {shift_id, employee_id, date, start, end, break_minutes, skill, forced, created_at}
  const geom = (s) => { // minutes locales absolues
    const st0 = dayOf(s.date) * 1440 + s.start
    const dur = s.end > s.start ? s.end - s.start : s.end + 1440 - s.start
    return { a: st0, b: st0 + dur, dur, worked: dur - s.break_minutes, week: weekOf(dayOf(s.date)) }
  }
  const byStart = (o) => (p, q) => geom(p).a - geom(q).a || cmp(p.shift_id, q.shift_id)
  const shiftsOf = (o, e) => Object.values(st.orgs[o]?.shifts ?? {}).filter((s) => s.employee_id === e).sort(byStart(o))
  function shiftView(s) {
    const g = geom(s)
    return {
      shift_id: s.shift_id, employee_id: s.employee_id, date: s.date, start: fmtHm(s.start), end: fmtHm(s.end),
      starts_at: local(g.a), ends_at: local(g.b), break_minutes: s.break_minutes, duration_minutes: g.dur,
      worked_minutes: g.worked, week: g.week, skill: s.skill, forced: s.forced,
    }
  }
  const weekWorked = (o, e, wk, exceptId) => shiftsOf(o, e).filter((s) => s.shift_id !== exceptId && geom(s).week === wk).reduce((n, s) => n + geom(s).worked, 0)
  function empView(o, e) {
    return {
      employee_id: e.employee_id, name: e.name, status: e.status, contract_minutes: e.contract_minutes, hourly_rate_cents: e.hourly_rate_cents,
      skills: e.skills, hired_at: e.hired_at, end_date: e.end_date, deactivated_at: e.deactivated_at, shift_count: shiftsOf(o, e.employee_id).length,
    }
  }
  // contrôles communs à add_shift / update_shift / reassign_shift (après NOT_FOUND)
  function checkShift(o, cand, force, exceptId) {
    const e = empOf(o, cand.employee_id)
    if (e.status !== 'active') fail('FAILED_PRECONDITION')
    if (cand.skill !== null && !e.skills.includes(cand.skill)) fail('FAILED_PRECONDITION')
    const r = rulesOf(o), g = geom(cand)
    if (cand.break_minutes >= g.dur) fail('OUT_OF_RANGE')
    if (g.dur > r.max_shift_minutes) fail('OUT_OF_RANGE')
    if (g.worked > BREAK_THRESHOLD && cand.break_minutes < BREAK_MIN) fail('OUT_OF_RANGE')
    const others = shiftsOf(o, cand.employee_id).filter((s) => s.shift_id !== exceptId)
    for (const s of others) { const h = geom(s); if (h.a < g.b && g.a < h.b) fail('CONFLICT') }
    if (!force) {
      let prev = null, next = null
      for (const s of others) { const h = geom(s); if (h.a < g.a) prev = h; else if (next === null) next = h }
      if ((prev && g.a - prev.b < r.min_rest_minutes) || (next && next.a - g.b < r.min_rest_minutes)) fail('FAILED_PRECONDITION')
      if (weekWorked(o, cand.employee_id, g.week, exceptId) + g.worked > r.max_weekly_minutes) fail('RESOURCE_EXHAUSTED')
    }
  }
  function pay(e, worked, r) {
    const regular = Math.min(worked, e.contract_minutes), over = worked - regular
    const t1 = Math.min(over, r.overtime_tier1_minutes), t2 = over - t1
    const total = halfUp(e.hourly_rate_cents * (regular * 100 + t1 * 125 + t2 * 150), 6000)
    const regPay = halfUp(e.hourly_rate_cents * regular * 100, 6000)
    return { worked_minutes: worked, regular_minutes: regular, overtime_tier1_minutes: t1, overtime_tier2_minutes: t2, regular_pay_cents: regPay, overtime_pay_cents: total - regPay, total_pay_cents: total }
  }
  const rulesView = (o) => ({ ...rulesOf(o) })

  const ops = {
    'staff.set_rules'(a) {
      const x = parse(a, { org: [id, true], max_weekly_minutes: [int(60, 4800), false, null], min_rest_minutes: [int(0, 1440), false, null], max_shift_minutes: [int(60, 1440), false, null], overtime_tier1_minutes: [int(0, 2400), false, null] })
      const keys = Object.keys(DEFAULT_RULES).filter((k) => x[k] !== null)
      if (keys.length === 0) BAD()
      if (x.max_weekly_minutes !== null && Object.values(st.orgs[x.org]?.employees ?? {}).some((e) => e.status === 'active' && e.contract_minutes > x.max_weekly_minutes)) fail('FAILED_PRECONDITION')
      const g = org(x.org, true); for (const k of keys) g.rules[k] = x[k]
      ctx.touch(); return { ok: true, org: x.org, ...rulesView(x.org) }
    },
    'staff.get_rules'(a) { const x = parse(a, { org: [id, true] }); return { ok: true, org: x.org, ...rulesView(x.org) } },
    'staff.hire'(a, req) {
      const x = parse(a, { org: [id, true], employee_id: [id, true], name: [name, true], contract_minutes: [int(0, 4800), true], hourly_rate_cents: [int(1, 100000), true], skills: [skills, false, []] })
      if (st.orgs[x.org]?.employees[x.employee_id]) fail('ALREADY_EXISTS')
      if (x.contract_minutes > rulesOf(x.org).max_weekly_minutes) fail('OUT_OF_RANGE')
      const e = { employee_id: x.employee_id, name: x.name, status: 'active', contract_minutes: x.contract_minutes, hourly_rate_cents: x.hourly_rate_cents, skills: x.skills, hired_at: req.at, end_date: null, deactivated_at: null }
      org(x.org, true).employees[x.employee_id] = e
      ctx.touch(); return { ok: true, ...empView(x.org, e) }
    },
    'staff.update_employee'(a) {
      const x = parse(a, { org: [id, true], employee_id: [id, true], name: [name, false, null], contract_minutes: [int(0, 4800), false, null], hourly_rate_cents: [int(1, 100000), false, null], skills: [skills, false, null] })
      const keys = ['name', 'contract_minutes', 'hourly_rate_cents', 'skills'].filter((k) => x[k] !== null)
      if (keys.length === 0) BAD()
      const e = empOf(x.org, x.employee_id)
      if (e.status !== 'active') fail('FAILED_PRECONDITION')
      if (x.contract_minutes !== null && x.contract_minutes > rulesOf(x.org).max_weekly_minutes) fail('OUT_OF_RANGE')
      for (const k of keys) e[k] = x[k]
      ctx.touch(); return { ok: true, ...empView(x.org, e) }
    },
    'staff.deactivate'(a, req) {
      const x = parse(a, { org: [id, true], employee_id: [id, true], effective_date: [date, true] })
      const e = empOf(x.org, x.employee_id)
      if (e.status !== 'active') fail('FAILED_PRECONDITION')
      const cut = dayOf(x.effective_date), sh = st.orgs[x.org].shifts
      const removed = shiftsOf(x.org, e.employee_id).filter((s) => dayOf(s.date) >= cut).map((s) => s.shift_id)
      for (const sid of removed) delete sh[sid]
      e.status = 'inactive'; e.end_date = x.effective_date; e.deactivated_at = req.at
      ctx.touch(); return { ok: true, employee_id: e.employee_id, status: e.status, end_date: e.end_date, removed_shifts: removed }
    },
    'staff.get_employee'(a) {
      const x = parse(a, { org: [id, true], employee_id: [id, true] })
      return { ok: true, ...empView(x.org, empOf(x.org, x.employee_id)) }
    },
    'staff.list_employees'(a) {
      const x = parse(a, { org: [id, true], status: [oneOf(['active', 'inactive']), false, null], skill: [skill, false, null], limit: [int(1, 100), false, 20], cursor: [id, false, null] })
      const emps = st.orgs[x.org]?.employees ?? {}, out = []
      let more = false
      for (const eid of Object.keys(emps).sort(cmp)) {
        const e = emps[eid]
        if ((x.cursor !== null && !(eid > x.cursor)) || (x.status && e.status !== x.status) || (x.skill && !e.skills.includes(x.skill))) continue
        if (out.length === x.limit) { more = true; break }
        out.push(empView(x.org, e))
      }
      return { ok: true, employees: out, next_cursor: more ? out[out.length - 1].employee_id : null }
    },
    'staff.add_shift'(a, req) {
      const x = parse(a, { org: [id, true], shift_id: [id, true], employee_id: [id, true], date: [date, true], start: [hm, true], end: [hmEnd, true], break_minutes: [int(0, 180), false, 0], skill: [nullable(skill), false, null], force: [bool, false, false] })
      if (st.orgs[x.org]?.shifts[x.shift_id]) fail('ALREADY_EXISTS')
      empOf(x.org, x.employee_id)
      const cand = { shift_id: x.shift_id, employee_id: x.employee_id, date: x.date, start: x.start, end: x.end, break_minutes: x.break_minutes, skill: x.skill, forced: x.force, created_at: req.at }
      checkShift(x.org, cand, x.force, null)
      org(x.org, true).shifts[x.shift_id] = cand
      ctx.touch(); const v = shiftView(cand)
      return { ok: true, ...v, week_worked_minutes: weekWorked(x.org, x.employee_id, v.week, null) }
    },
    'staff.update_shift'(a) {
      const x = parse(a, { org: [id, true], shift_id: [id, true], date: [date, false, null], start: [hm, false, null], end: [hmEnd, false, null], break_minutes: [int(0, 180), false, null], skill: [nullable(skill), false, undefined], force: [bool, false, false] })
      if (x.date === null && x.start === null && x.end === null && x.break_minutes === null && x.skill === undefined) BAD()
      const cur = st.orgs[x.org]?.shifts[x.shift_id] ?? fail('NOT_FOUND')
      const cand = { ...cur, forced: x.force }
      for (const k of ['date', 'start', 'end', 'break_minutes']) if (x[k] !== null) cand[k] = x[k]
      if (x.skill !== undefined) cand.skill = x.skill
      checkShift(x.org, cand, x.force, cur.shift_id)
      st.orgs[x.org].shifts[cur.shift_id] = cand
      ctx.touch(); const v = shiftView(cand)
      return { ok: true, ...v, week_worked_minutes: weekWorked(x.org, cand.employee_id, v.week, null) }
    },
    'staff.reassign_shift'(a) {
      const x = parse(a, { org: [id, true], shift_id: [id, true], employee_id: [id, true], force: [bool, false, false] })
      const cur = st.orgs[x.org]?.shifts[x.shift_id] ?? fail('NOT_FOUND')
      empOf(x.org, x.employee_id)
      if (cur.employee_id === x.employee_id) fail('CONFLICT')
      const cand = { ...cur, employee_id: x.employee_id, forced: x.force }
      checkShift(x.org, cand, x.force, cur.shift_id)
      st.orgs[x.org].shifts[cur.shift_id] = cand
      ctx.touch(); const v = shiftView(cand)
      return { ok: true, ...v, previous_employee_id: cur.employee_id, week_worked_minutes: weekWorked(x.org, cand.employee_id, v.week, null) }
    },
    'staff.remove_shift'(a) {
      const x = parse(a, { org: [id, true], shift_id: [id, true] })
      const cur = st.orgs[x.org]?.shifts[x.shift_id] ?? fail('NOT_FOUND')
      delete st.orgs[x.org].shifts[x.shift_id]
      ctx.touch(); return { ok: true, shift_id: cur.shift_id, employee_id: cur.employee_id, week: geom(cur).week }
    },
    'staff.week_schedule'(a) {
      const x = parse(a, { org: [id, true], week: [week, true], format: [oneOf(['json', 'csv']), false, 'json'] })
      const mon = weekMonday(x.week), g = st.orgs[x.org], r = rulesOf(x.org)
      const emps = []
      let tw = 0, to = 0, tc = 0
      for (const eid of Object.keys(g?.employees ?? {}).sort(cmp)) {
        const e = g.employees[eid]
        const sh = shiftsOf(x.org, eid).filter((s) => geom(s).week === x.week)
        if (e.status !== 'active' && sh.length === 0) continue
        const days = [0, 0, 0, 0, 0, 0, 0]
        for (const s of sh) days[dayOf(s.date) - mon] += geom(s).worked
        const worked = days.reduce((n, v) => n + v, 0), over = Math.max(0, worked - e.contract_minutes)
        tw += worked; to += over; tc += sh.length
        emps.push({ employee_id: eid, name: e.name, status: e.status, contract_minutes: e.contract_minutes, worked_minutes: worked, overtime_minutes: over, over_max: worked > r.max_weekly_minutes, days, shifts: sh.map(shiftView) })
      }
      const base = { ok: true, week: x.week, from: dateOfDay(mon), to: dateOfDay(mon + 6) }
      if (x.format === 'csv') {
        const q = (v) => { const s = String(v); return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s }
        let csv = 'employee_id,name,date,start,end,break_minutes,worked_minutes,skill,forced\r\n'
        for (const e of emps) for (const s of e.shifts) csv += [e.employee_id, e.name, s.date, s.start, s.end, s.break_minutes, s.worked_minutes, s.skill ?? '', s.forced].map(q).join(',') + '\r\n'
        return { ...base, format: 'csv', csv }
      }
      return { ...base, format: 'json', employees: emps, totals: { worked_minutes: tw, overtime_minutes: to, shift_count: tc } }
    },
    'staff.timesheet'(a) {
      const x = parse(a, { org: [id, true], employee_id: [id, true], week: [week, true] })
      const e = empOf(x.org, x.employee_id)
      const sh = shiftsOf(x.org, e.employee_id).filter((s) => geom(s).week === x.week)
      const worked = sh.reduce((n, s) => n + geom(s).worked, 0)
      return { ok: true, employee_id: e.employee_id, week: x.week, contract_minutes: e.contract_minutes, hourly_rate_cents: e.hourly_rate_cents, ...pay(e, worked, rulesOf(x.org)), shift_ids: sh.map((s) => s.shift_id) }
    },
    'staff.violations'(a) {
      const x = parse(a, { org: [id, true], week: [week, true] })
      const g = st.orgs[x.org], r = rulesOf(x.org), out = []
      for (const eid of Object.keys(g?.employees ?? {}).sort(cmp)) {
        const all = shiftsOf(x.org, eid), v = []
        let worked = 0
        all.forEach((s, i) => {
          const h = geom(s); if (h.week !== x.week) return
          worked += h.worked
          if (h.dur > r.max_shift_minutes) v.push({ type: 'max_shift', employee_id: eid, shift_id: s.shift_id, minutes: h.dur, limit: r.max_shift_minutes })
          if (i > 0) { const gap = h.a - geom(all[i - 1]).b; if (gap < r.min_rest_minutes) v.push({ type: 'rest', employee_id: eid, shift_id: s.shift_id, minutes: gap, limit: r.min_rest_minutes }) }
        })
        if (worked > r.max_weekly_minutes) v.push({ type: 'weekly_max', employee_id: eid, shift_id: null, minutes: worked, limit: r.max_weekly_minutes })
        v.sort((p, q) => cmp(p.type, q.type) || (p.shift_id === null ? 1 : q.shift_id === null ? -1 : cmp(p.shift_id, q.shift_id)))
        out.push(...v)
      }
      return { ok: true, week: x.week, count: out.length, violations: out }
    },
  }
  return {
    operations: Object.fromEntries(Object.entries(ops).map(([k, f]) => [k, (args, req) => {
      try { return f(args, req) } catch (e) { if (e instanceof Fail) return { ok: false, error: e.code }; throw e }
    }])),
    snapshot: () => st,
    api: {
      orgs: () => Object.keys(st.orgs).sort(cmp),
      employees: (o) => Object.keys(st.orgs[o]?.employees ?? {}).sort(cmp).map((eid) => {
        const e = st.orgs[o].employees[eid]
        return { employee_id: eid, name: e.name, status: e.status, contract_minutes: e.contract_minutes, hourly_rate_cents: e.hourly_rate_cents }
      }),
      weeklyHours(o) {
        const g = st.orgs[o], rows = new Map()
        for (const s of Object.values(g?.shifts ?? {})) {
          const h = geom(s), k = `${s.employee_id}\u0000${h.week}`
          const r = rows.get(k) ?? { employee_id: s.employee_id, week: h.week, worked_minutes: 0, shift_count: 0 }
          r.worked_minutes += h.worked; r.shift_count++; rows.set(k, r)
        }
        return [...rows.values()].sort((p, q) => cmp(p.employee_id, q.employee_id) || cmp(p.week, q.week)).map((r) => {
          const c = g.employees[r.employee_id].contract_minutes
          return { employee_id: r.employee_id, week: r.week, worked_minutes: r.worked_minutes, regular_minutes: Math.min(r.worked_minutes, c), overtime_minutes: Math.max(0, r.worked_minutes - c), shift_count: r.shift_count }
        })
      },
    },
  }
}
