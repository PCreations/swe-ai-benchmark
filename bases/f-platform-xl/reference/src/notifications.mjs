// Module de fond `notifications` (F-PLATFORM-XL) — référence compacte. Voir modules/notifications.md.
const ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/
const NAME = /^[a-z][a-z0-9_]{0,31}$/
const LOCALES = ['fr', 'en', 'de', 'es', 'it', 'pt']
const CATEGORIES = ['account', 'billing', 'security', 'activity', 'marketing']
const CHANNELS = ['email', 'sms', 'push', 'inapp']
const DIGESTS = ['immediate', 'hourly', 'daily']
const STATUSES = ['sent', 'deferred', 'digest_pending', 'digested', 'cancelled']
const FILTERS = ['upper', 'lower', 'number', 'money', 'date']
const DEFAULT_CHANNELS = { account: ['email', 'inapp'], billing: ['email', 'inapp'], security: ['email', 'sms'], activity: ['push', 'inapp'], marketing: [] }
const GROUP_SEP = { fr: ' ', en: ',', de: '.', es: '.', it: '.', pt: '.' }
const MONTHS = {
  fr: ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre'],
  en: ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'],
  de: ['Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August', 'September', 'Oktober', 'November', 'Dezember'],
  es: ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'],
  it: ['gennaio', 'febbraio', 'marzo', 'aprile', 'maggio', 'giugno', 'luglio', 'agosto', 'settembre', 'ottobre', 'novembre', 'dicembre'],
  pt: ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro'],
}
const DIGEST_PHRASE = {
  fr: { one: '# nouvelle notification', many: '# de nouvelles notifications', other: '# nouvelles notifications' },
  en: { one: '# new notification', other: '# new notifications' },
  de: { one: '# neue Benachrichtigung', other: '# neue Benachrichtigungen' },
  es: { one: '# notificación nueva', many: '# de notificaciones nuevas', other: '# notificaciones nuevas' },
  it: { one: '# nuova notifica', many: '# di nuove notifiche', other: '# nuove notifiche' },
  pt: { one: '# nova notificação', many: '# de novas notificações', other: '# novas notificações' },
}

class Fail extends Error { constructor(code) { super(code); this.code = code } }
const fail = (c) => { throw new Fail(c) }
const own = (m, k) => (Object.hasOwn(m, k) ? m[k] : undefined)
const IA = 'INVALID_ARGUMENT'
const cps = (s) => [...s].length
const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)
const isInt = (v) => Number.isSafeInteger(v)
const str = (min, max) => (v) => typeof v === 'string' && cps(v) >= min && cps(v) <= max
const id = (v) => typeof v === 'string' && ID.test(v)
const oneOf = (list) => (v) => list.includes(v)
const int = (min, max) => (v) => isInt(v) && v >= min && v <= max
const HHMM = /^([01][0-9]|2[0-3]):[0-5][0-9]$/
const CURSOR = /^[0-9]{1,9}$/
function check(args, spec) {
  if (!isObj(args)) fail(IA)
  for (const k of Object.keys(args)) if (!Object.hasOwn(spec, k)) fail(IA)
  for (const [k, [req, ok, nullable]] of Object.entries(spec)) {
    if (!Object.hasOwn(args, k)) { if (req) fail(IA); continue }
    const v = args[k]
    if (v === null) { if (!nullable) fail(IA); continue }
    if (!ok(v)) fail(IA)
  }
}
const sp = (s) => s.replace(/^ +| +$/g, '')
const toSec = (at) => Date.UTC(+at.slice(0, 4), +at.slice(5, 7) - 1, +at.slice(8, 10), +at.slice(11, 13), +at.slice(14, 16), +at.slice(17, 19)) / 1000
const fromSec = (s) => new Date(s * 1000).toISOString().slice(0, 19) + 'Z'
function nextLocal(sec, off, minuteOfDay) {
  const local = sec + off * 60
  let cand = Math.floor(local / 86400) * 86400 + minuteOfDay * 60
  if (cand <= local) cand += 86400
  return cand - off * 60
}
const nextLocalHour = (sec, off) => Math.floor((sec + off * 60) / 3600) * 3600 + 3600 - off * 60
const minutes = (hhmm) => +hhmm.slice(0, 2) * 60 + +hhmm.slice(3, 5)
function inQuiet(sec, off, q) {
  const l = sec + off * 60
  const m = Math.floor((((l % 86400) + 86400) % 86400) / 60)
  const s = minutes(q.start), e = minutes(q.end)
  return s < e ? m >= s && m < e : m >= s || m < e
}
function trunc(s, n) { const a = [...s]; return a.length <= n ? s : a.slice(0, n - 1).join('') + '…' }

// ---- langues ----
function pluralCat(loc, n) {
  const a = Math.abs(n)
  if (loc === 'en' || loc === 'de') return a === 1 ? 'one' : 'other'
  if (loc === 'fr' || loc === 'pt') { if (a === 0 || a === 1) return 'one' } else if (a === 1) return 'one'
  if (a !== 0 && a % 1000000 === 0) return 'many'
  return 'other'
}
function groupDigits(loc, digits) {
  if (digits.length < (loc === 'es' ? 5 : 4)) return digits
  let out = ''
  for (let i = 0; i < digits.length; i++) {
    if (i > 0 && (digits.length - i) % 3 === 0) out += GROUP_SEP[loc]
    out += digits[i]
  }
  return out
}
const fmtNumber = (loc, n) => (n < 0 ? '-' : '') + groupDigits(loc, String(Math.abs(n)))
function fmtMoney(loc, c) {
  const a = Math.abs(c), u = groupDigits(loc, String(Math.floor(a / 100))), cc = String(a % 100).padStart(2, '0'), s = c < 0 ? '-' : ''
  return loc === 'en' ? `${s}€${u}.${cc}` : `${s}${u},${cc} €`
}
function validDate(v) {
  if (typeof v !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(v)) return false
  const y = +v.slice(0, 4), m = +v.slice(5, 7), d = +v.slice(8, 10)
  if (y < 1 || m < 1 || m > 12 || d < 1) return false
  const leap = (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0
  return d <= [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
}
function fmtDate(loc, v) {
  const y = v.slice(0, 4), mn = MONTHS[loc][+v.slice(5, 7) - 1], d = +v.slice(8, 10)
  switch (loc) {
    case 'fr': return `${d === 1 ? '1er' : d} ${mn} ${y}`
    case 'en': return `${mn} ${d}, ${y}`
    case 'de': return `${d}. ${mn} ${y}`
    case 'it': return `${d} ${mn} ${y}`
    default: return `${d} de ${mn} de ${y}`
  }
}

// ---- gabarits ----
function parse(text) {
  const parts = []
  let i = 0
  for (;;) {
    const j = text.indexOf('{{', i)
    if (j < 0) { if (i < text.length) parts.push({ lit: text.slice(i) }); return parts }
    if (j > i) parts.push({ lit: text.slice(i, j) })
    const k = text.indexOf('}}', j + 2)
    if (k < 0) return null
    const spec = sp(text.slice(j + 2, k))
    if (spec.includes('{{')) return null
    const bar = spec.indexOf('|')
    const name = bar < 0 ? spec : sp(spec.slice(0, bar))
    if (!NAME.test(name)) return null
    const ph = { name, filter: null }
    if (bar >= 0) {
      const f = sp(spec.slice(bar + 1))
      if (f.startsWith('plural:')) {
        ph.filter = 'plural'; ph.forms = {}
        for (const form of f.slice(7).split(';')) {
          const e = form.indexOf('=')
          if (e < 0) return null
          const cat = sp(form.slice(0, e))
          if (!['one', 'many', 'other'].includes(cat) || Object.hasOwn(ph.forms, cat)) return null
          ph.forms[cat] = form.slice(e + 1)
        }
        if (!Object.hasOwn(ph.forms, 'other')) return null
      } else if (FILTERS.includes(f)) ph.filter = f
      else return null
    }
    parts.push(ph)
    i = k + 2
  }
}
function render(text, loc, vars) {
  let out = ''
  for (const p of parse(text)) {
    if (p.lit !== undefined) { out += p.lit; continue }
    if (!Object.hasOwn(vars, p.name)) fail('FAILED_PRECONDITION')
    const v = vars[p.name], s = typeof v === 'string'
    switch (p.filter) {
      case null: out += s ? v.normalize('NFC') : String(v); break
      case 'upper': if (!s) fail('FAILED_PRECONDITION'); out += v.normalize('NFC').toUpperCase(); break
      case 'lower': if (!s) fail('FAILED_PRECONDITION'); out += v.normalize('NFC').toLowerCase(); break
      case 'number': if (s) fail('FAILED_PRECONDITION'); out += fmtNumber(loc, v); break
      case 'money': if (s) fail('FAILED_PRECONDITION'); out += fmtMoney(loc, v); break
      case 'date': if (!validDate(v)) fail('FAILED_PRECONDITION'); out += fmtDate(loc, v); break
      case 'plural': {
        if (s) fail('FAILED_PRECONDITION')
        const form = p.forms[pluralCat(loc, v)] ?? p.forms.other
        out += form.split('#').join(fmtNumber(loc, v))
      }
    }
  }
  return out
}
function forChannel(ch, subject, body) {
  if (ch === 'sms') return { subject: null, body: trunc(body, 160) }
  if (ch === 'push') return { subject: trunc(subject, 65), body: trunc(body, 120) }
  return { subject, body }
}
const varsOk = (v) => isObj(v) && Object.keys(v).length <= 50 && Object.entries(v).every(([k, x]) => NAME.test(k) && ((typeof x === 'string' && cps(x) <= 500) || (isInt(x) && Math.abs(x) <= 1e15)))
const translationOk = (t) => isObj(t) && Object.keys(t).length === 3 && LOCALES.includes(t.locale)
  && typeof t.subject === 'string' && typeof t.body === 'string' && cps(t.body.normalize('NFC')) >= 1 && cps(t.body.normalize('NFC')) <= 2000
  && cps(t.subject.normalize('NFC')) <= 200 && parse(t.subject.normalize('NFC')) !== null && parse(t.body.normalize('NFC')) !== null

export function createModule(ctx) {
  const state = ctx.state ?? { orgs: {} }
  const org = (o) => (own(state.orgs, o) ?? (state.orgs[o] = { templates: {}, prefs: {}, notifs: {}, nseq: 0, digests: {}, dseq: 0 }))
  const peek = (o) => own(state.orgs, o) ?? { templates: {}, prefs: {}, notifs: {}, nseq: 0, digests: {}, dseq: 0 }

  function defaultPrefs(recipient) {
    return { recipient, locale: null, utc_offset_minutes: 0, quiet_hours: null, digest_hour: 8,
      categories: CATEGORIES.map((c) => ({ category: c, channels: [...DEFAULT_CHANNELS[c]], digest: 'immediate' })), customized: false }
  }
  const prefsOf = (o, r) => own(peek(o).prefs, r) ?? defaultPrefs(r)
  function resolveLocale(tpl, ver, wanted) {
    const loc = wanted && ver.translations[wanted] ? wanted : ver.default_locale
    return { locale: loc, fallback: wanted ? loc !== wanted : false }
  }
  function notifView(n) {
    const { seq, ...rest } = n
    return { ok: true, ...structuredClone(rest) }
  }
  function tplSummary(id, t) {
    const v = t.versions[t.versions.length - 1]
    return { template_id: id, category: t.category, version: v.version, default_locale: v.default_locale,
      locales: LOCALES.filter((l) => v.translations[l]), archived: t.archived }
  }

  const ops = {
    'notifications.upsert_template'(a, req) {
      check(a, { org: [1, id], template_id: [1, id], category: [1, oneOf(CATEGORIES)], default_locale: [1, oneOf(LOCALES)],
        translations: [1, (v) => Array.isArray(v) && v.length >= 1 && v.length <= 6 && v.every(translationOk)], expected_version: [0, int(0, 1e9)] })
      const locs = a.translations.map((t) => t.locale)
      if (new Set(locs).size !== locs.length || !locs.includes(a.default_locale)) fail(IA)
      const t = own(peek(a.org).templates, a.template_id)
      const current = t ? t.versions.length : 0
      if (a.expected_version !== undefined && a.expected_version !== current) fail('CONFLICT')
      if (t && t.archived) fail('FAILED_PRECONDITION')
      if (t && t.category !== a.category) fail('FAILED_PRECONDITION')
      const translations = {}
      for (const tr of a.translations) translations[tr.locale] = { subject: tr.subject.normalize('NFC'), body: tr.body.normalize('NFC') }
      const tpl = t ?? (org(a.org).templates[a.template_id] = { category: a.category, archived: false, versions: [] })
      tpl.versions.push({ version: current + 1, default_locale: a.default_locale, translations, created_at: req.at })
      ctx.touch()
      return { ok: true, template_id: a.template_id, version: current + 1, category: a.category, default_locale: a.default_locale,
        locales: LOCALES.filter((l) => translations[l]), created: current === 0 }
    },
    'notifications.get_template'(a) {
      check(a, { org: [1, id], template_id: [1, id], version: [0, int(1, 1e9)] })
      const t = own(peek(a.org).templates, a.template_id)
      if (!t) fail('NOT_FOUND')
      const v = t.versions[(a.version ?? t.versions.length) - 1]
      if (!v) fail('NOT_FOUND')
      return { ok: true, template_id: a.template_id, category: t.category, archived: t.archived, version: v.version, latest_version: t.versions.length,
        default_locale: v.default_locale, translations: LOCALES.filter((l) => v.translations[l]).map((l) => ({ locale: l, ...v.translations[l] })), created_at: v.created_at }
    },
    'notifications.list_templates'(a) {
      check(a, { org: [1, id], category: [0, oneOf(CATEGORIES)], include_archived: [0, (v) => typeof v === 'boolean'], cursor: [0, id], limit: [0, int(1, 100)] })
      const all = Object.entries(peek(a.org).templates)
        .filter(([k, t]) => (a.category === undefined || t.category === a.category) && (a.include_archived || !t.archived) && (a.cursor === undefined || k > a.cursor))
        .sort(([x], [y]) => (x < y ? -1 : x > y ? 1 : 0))
      const lim = a.limit ?? 20, page = all.slice(0, lim)
      return { ok: true, items: page.map(([k, t]) => tplSummary(k, t)), next_cursor: all.length > lim ? page[page.length - 1][0] : null }
    },
    'notifications.archive_template'(a) {
      check(a, { org: [1, id], template_id: [1, id] })
      const t = own(peek(a.org).templates, a.template_id)
      if (!t) fail('NOT_FOUND')
      if (t.archived) fail('FAILED_PRECONDITION')
      t.archived = true; ctx.touch()
      return { ok: true, template_id: a.template_id, archived: true, version: t.versions.length }
    },
    'notifications.preview'(a) {
      check(a, { org: [1, id], template_id: [1, id], vars: [1, varsOk], locale: [0, oneOf(LOCALES)], channel: [0, oneOf(CHANNELS)], version: [0, int(1, 1e9)] })
      const t = own(peek(a.org).templates, a.template_id)
      if (!t) fail('NOT_FOUND')
      const v = t.versions[(a.version ?? t.versions.length) - 1]
      if (!v) fail('NOT_FOUND')
      const { locale, fallback } = resolveLocale(t, v, a.locale)
      const tr = v.translations[locale]
      const subject = render(tr.subject, locale, a.vars), body = render(tr.body, locale, a.vars)
      const channel = a.channel ?? 'email'
      return { ok: true, template_id: a.template_id, version: v.version, locale, fallback, channel, ...forChannel(channel, subject, body) }
    },
    'notifications.set_preferences'(a) {
      const catOk = (e) => isObj(e) && Object.keys(e).length === 3 && CATEGORIES.includes(e.category) && DIGESTS.includes(e.digest)
        && Array.isArray(e.channels) && e.channels.length <= 4 && e.channels.every((c) => CHANNELS.includes(c)) && new Set(e.channels).size === e.channels.length
      check(a, { org: [1, id], recipient: [1, id], locale: [0, oneOf(LOCALES), true], utc_offset_minutes: [0, (v) => int(-720, 840)(v) && v % 15 === 0],
        quiet_hours: [0, (v) => isObj(v) && Object.keys(v).length === 2 && HHMM.test(v.start) && HHMM.test(v.end) && v.start !== v.end, true],
        digest_hour: [0, int(0, 23)],
        categories: [0, (v) => Array.isArray(v) && v.length <= 5 && v.every(catOk) && new Set(v.map((e) => e.category)).size === v.length] })
      const p = structuredClone(prefsOf(a.org, a.recipient))
      for (const k of ['locale', 'utc_offset_minutes', 'digest_hour']) if (Object.hasOwn(a, k)) p[k] = a[k]
      if (Object.hasOwn(a, 'quiet_hours')) p.quiet_hours = a.quiet_hours && { start: a.quiet_hours.start, end: a.quiet_hours.end }
      for (const e of a.categories ?? []) {
        const c = p.categories.find((x) => x.category === e.category)
        c.channels = CHANNELS.filter((ch) => e.channels.includes(ch)); c.digest = e.digest
      }
      const sec = p.categories.find((x) => x.category === 'security')
      if (!sec.channels.includes('email') || sec.digest !== 'immediate') fail('FAILED_PRECONDITION')
      p.customized = true
      org(a.org).prefs[a.recipient] = p; ctx.touch()
      return { ok: true, ...structuredClone(p) }
    },
    'notifications.get_preferences'(a) {
      check(a, { org: [1, id], recipient: [1, id] })
      return { ok: true, ...structuredClone(prefsOf(a.org, a.recipient)) }
    },
    'notifications.send'(a, req) {
      check(a, { org: [1, id], notification_id: [1, id], recipient: [1, id], template_id: [1, id], vars: [1, varsOk], locale: [0, oneOf(LOCALES)] })
      const o = peek(a.org)
      if (own(o.notifs, a.notification_id)) fail('ALREADY_EXISTS')
      const t = own(o.templates, a.template_id)
      if (!t) fail('NOT_FOUND')
      if (t.archived) fail('FAILED_PRECONDITION')
      const v = t.versions[t.versions.length - 1]
      const p = prefsOf(a.org, a.recipient)
      const { locale, fallback } = resolveLocale(t, v, a.locale ?? p.locale)
      const subject = render(v.translations[locale].subject, locale, a.vars), body = render(v.translations[locale].body, locale, a.vars)
      const sec = toSec(req.at), cat = p.categories.find((c) => c.category === t.category)
      const deliveries = cat.channels.map((ch) => {
        let status = 'sent', release = null
        if (t.category !== 'security') {
          if (ch === 'email' && cat.digest !== 'immediate') {
            status = 'digest_pending'
            release = cat.digest === 'hourly' ? nextLocalHour(sec, p.utc_offset_minutes) : nextLocal(sec, p.utc_offset_minutes, p.digest_hour * 60)
          } else if ((ch === 'sms' || ch === 'push') && p.quiet_hours && inQuiet(sec, p.utc_offset_minutes, p.quiet_hours)) {
            status = 'deferred'; release = nextLocal(sec, p.utc_offset_minutes, minutes(p.quiet_hours.end))
          }
        }
        return { channel: ch, status, ...forChannel(ch, subject, body), release_at: release === null ? null : fromSec(release), digest_id: null, read_at: null }
      })
      const w = org(a.org)
      const n = { notification_id: a.notification_id, seq: ++w.nseq, recipient: a.recipient, template_id: a.template_id, template_version: v.version,
        category: t.category, locale, fallback, created_at: req.at, subject, body, deliveries }
      w.notifs[a.notification_id] = n; ctx.touch()
      return notifView(n)
    },
    'notifications.flush'(a, req) {
      check(a, { org: [1, id] })
      const o = peek(a.org), now = toSec(req.at)
      const notifs = Object.values(o.notifs).sort((x, y) => x.seq - y.seq)
      const due = []
      for (const n of notifs) for (const d of n.deliveries) if (d.status === 'deferred' && toSec(d.release_at) <= now) due.push([n, d])
      due.sort(([n1, d1], [n2, d2]) => toSec(d1.release_at) - toSec(d2.release_at) || n1.seq - n2.seq || CHANNELS.indexOf(d1.channel) - CHANNELS.indexOf(d2.channel))
      const released = due.map(([n, d]) => { d.status = 'sent'; return { notification_id: n.notification_id, channel: d.channel, release_at: d.release_at } })
      const groups = new Map()
      for (const n of notifs) for (const d of n.deliveries) {
        if (d.status !== 'digest_pending' || toSec(d.release_at) > now) continue
        const key = `${d.release_at}\u0000${n.recipient}\u0000${n.category}`
        if (!groups.has(key)) groups.set(key, { release_at: d.release_at, recipient: n.recipient, category: n.category, items: [] })
        groups.get(key).items.push([n, d])
      }
      const ordered = [...groups.values()].sort((x, y) => toSec(x.release_at) - toSec(y.release_at) || (x.recipient < y.recipient ? -1 : x.recipient > y.recipient ? 1 : 0) || CATEGORIES.indexOf(x.category) - CATEGORIES.indexOf(y.category))
      const digests = []
      if (released.length || ordered.length) ctx.touch()
      const w = ordered.length ? org(a.org) : o
      for (const g of ordered) {
        const digest_id = 'DG-' + String(++w.dseq).padStart(6, '0')
        const loc = g.items[0][0].locale, count = g.items.length
        const ph = DIGEST_PHRASE[loc]
        const subject = (ph[pluralCat(loc, count)] ?? ph.other).split('#').join(fmtNumber(loc, count))
        const body = g.items.map(([n]) => '- ' + (n.subject !== '' ? n.subject : trunc(n.body.split('\n')[0], 60))).join('\n')
        for (const [, d] of g.items) { d.status = 'digested'; d.digest_id = digest_id }
        w.digests[digest_id] = { digest_id, recipient: g.recipient, category: g.category, locale: loc, release_at: g.release_at, created_at: req.at,
          count, notification_ids: g.items.map(([n]) => n.notification_id), subject, body }
        digests.push({ digest_id, recipient: g.recipient, category: g.category, count })
      }
      return { ok: true, released, digests }
    },
    'notifications.get_notification'(a) {
      check(a, { org: [1, id], notification_id: [1, id] })
      const n = own(peek(a.org).notifs, a.notification_id)
      if (!n) fail('NOT_FOUND')
      return notifView(n)
    },
    'notifications.list_notifications'(a) {
      check(a, { org: [1, id], recipient: [0, id], category: [0, oneOf(CATEGORIES)], status: [0, oneOf(STATUSES)], cursor: [0, (v) => typeof v === 'string' && CURSOR.test(v)], limit: [0, int(1, 100)] })
      const after = a.cursor === undefined ? 0 : Number(a.cursor)
      const all = Object.values(peek(a.org).notifs).filter((n) => n.seq > after && (a.recipient === undefined || n.recipient === a.recipient)
        && (a.category === undefined || n.category === a.category) && (a.status === undefined || n.deliveries.some((d) => d.status === a.status))).sort((x, y) => x.seq - y.seq)
      const lim = a.limit ?? 20, page = all.slice(0, lim)
      return { ok: true, items: page.map((n) => ({ notification_id: n.notification_id, recipient: n.recipient, template_id: n.template_id, category: n.category,
        created_at: n.created_at, deliveries: n.deliveries.map((d) => ({ channel: d.channel, status: d.status })) })),
        next_cursor: all.length > lim ? String(page[page.length - 1].seq) : null }
    },
    'notifications.mark_read'(a, req) {
      check(a, { org: [1, id], notification_id: [1, id] })
      const n = own(peek(a.org).notifs, a.notification_id)
      if (!n) fail('NOT_FOUND')
      const d = n.deliveries.find((x) => x.channel === 'inapp')
      if (!d) fail('FAILED_PRECONDITION')
      const changed = d.read_at === null
      if (changed) { d.read_at = req.at; ctx.touch() }
      return { ok: true, notification_id: n.notification_id, read_at: d.read_at, changed }
    },
    'notifications.cancel'(a) {
      check(a, { org: [1, id], notification_id: [1, id] })
      const n = own(peek(a.org).notifs, a.notification_id)
      if (!n) fail('NOT_FOUND')
      const pend = n.deliveries.filter((d) => d.status === 'deferred' || d.status === 'digest_pending')
      if (!pend.length) fail('FAILED_PRECONDITION')
      for (const d of pend) d.status = 'cancelled'
      ctx.touch()
      return { ok: true, notification_id: n.notification_id, cancelled: pend.map((d) => d.channel) }
    },
    'notifications.get_digest'(a) {
      check(a, { org: [1, id], digest_id: [1, id] })
      const d = own(peek(a.org).digests, a.digest_id)
      if (!d) fail('NOT_FOUND')
      return { ok: true, ...structuredClone(d) }
    },
  }
  const operations = {}
  for (const [k, f] of Object.entries(ops)) operations[k] = (args, req) => {
    try { return f(args, req) } catch (e) { if (e instanceof Fail) return { ok: false, error: e.code }; throw e }
  }
  return { operations, snapshot: () => state }
}
