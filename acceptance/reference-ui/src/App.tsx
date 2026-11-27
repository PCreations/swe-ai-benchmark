// Reference UI: a single-page application entirely driven by the UI map of
// (period, revision). History API routing, session context kept across reloads
// (localStorage), detail view refreshed after a mutation, confirmation
// dialogs, required-field validation.
import { createContext, useCallback, useContext, useEffect, useId, useMemo, useRef, useState, type FormEvent, type MouseEvent, type ReactNode } from 'react'

import { display, read, typed, type Rendering } from './formats'
import type { Field, Operation, Page, Result, ResultTable, Settings, UiMap, View } from './map'

interface SessionContext {
  tenant: string
  actor: string
  version: string
}
const STORAGE_KEY = 'reference-ui.context'

interface World {
  map: UiMap
  view: View
  context: SessionContext
  actorSent: () => string
  rendering: Rendering
  defect: (name: string) => boolean
  go: (path: string) => void
}
const WorldCtx = createContext<World | null>(null)
const useWorld = (): World => useContext(WorldCtx) as World

function loadContext(defects: string[]): SessionContext {
  const empty = { tenant: '', actor: '', version: 'v1' }
  if (defects.includes('context-not-kept')) return empty
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null') as Partial<SessionContext> | null
    return { ...empty, ...(raw ?? {}) }
  } catch {
    return empty
  }
}

export function App({ map, settings }: { map: UiMap; settings: Settings }) {
  const defects = settings.defects
  const [context, setContext] = useState<SessionContext>(() => loadContext(defects))
  const [path, setPath] = useState(() => window.location.pathname)
  const initialActor = useRef(context.actor)
  const contextRef = useRef(context)
  contextRef.current = context

  useEffect(() => {
    const onPop = () => setPath(window.location.pathname)
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

  const go = useCallback((to: string) => {
    if (window.location.pathname !== to) window.history.pushState(null, '', to)
    setPath(to)
  }, [])

  const change = (partial: Partial<SessionContext>) => {
    const next = { ...context, ...partial }
    setContext(next)
    if (!defects.includes('context-not-kept')) localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
    // Switching version switches vocabulary and routes: back to the home page.
    if (partial.version !== undefined && partial.version !== context.version) go('/app/')
  }

  const view = useMemo(() => map.views.find((v) => v.version === context.version) ?? map.views[0], [map, context.version])
  const world: World = {
    map,
    view,
    context,
    actorSent: () => (defects.includes('wrong-actor') ? initialActor.current : contextRef.current.actor),
    rendering: { formats: map.formats, enums: map.enums, defects },
    defect: (name) => defects.includes(name),
    go,
  }

  // Route resolution: the page, and the identifier of its resource when there is one.
  let page: Page | undefined
  let target: string | null = null
  for (const p of view.pages) {
    if (path === p.route || path === p.route + '/') page = p
    else if (p.target && path.startsWith(p.route + '/')) {
      page = p
      try {
        target = decodeURIComponent(path.slice(p.route.length + 1))
      } catch {
        target = null
      }
    }
  }
  const home = path === '/app/' || path === '/app'

  const link = (to: string, name: string) => (
    <a
      href={to}
      onClick={(e: MouseEvent) => {
        if (defects.includes('full-page-navigation')) return
        e.preventDefault()
        go(to)
      }}
    >
      {name}
    </a>
  )
  // Navigation: one link per page (flat) or per section (tabs).
  const entries: { name: string; route: string }[] = []
  for (const p of view.pages) {
    const name = p.access[0].name
    if (!entries.some((e) => e.name === name)) entries.push({ name, route: p.route })
  }
  const tabs = page && page.access.length > 1 ? view.pages.filter((p) => p.access[0].name === page!.access[0].name) : []

  return (
    <WorldCtx.Provider value={world}>
      <header>
        <form aria-label={map.context.name} onSubmit={(e) => e.preventDefault()}>
          {map.context.tenant && (
            <>
              <label htmlFor="context-tenant">{map.context.tenant.label}</label>
              <input id="context-tenant" type="text" value={context.tenant} onChange={(e) => change({ tenant: e.target.value })} />
            </>
          )}
          {map.context.actor && (
            <>
              <label htmlFor="context-actor">{map.context.actor.label}</label>
              <input id="context-actor" type="text" value={context.actor} onChange={(e) => change({ actor: e.target.value })} />
            </>
          )}
          {map.context.version && (
            <>
              <label htmlFor="context-version">{map.context.version.label}</label>
              <select id="context-version" value={context.version} onChange={(e) => change({ version: e.target.value })}>
                {map.context.version.options.map((o) => (
                  <option key={o} value={o}>
                    {o}
                  </option>
                ))}
              </select>
            </>
          )}
        </form>
        <nav aria-label={map.navigation.name}>
          {link('/app/', map.home.title)}
          {entries.map((e) => (
            <span key={e.name}> {link(e.route, e.name)}</span>
          ))}
        </nav>
      </header>
      <main>
        {tabs.length > 0 && (
          <div role="tablist" aria-label={map.navigation.tabs ?? undefined}>
            {tabs.map((p) => (
              <button key={p.id} role="tab" type="button" aria-selected={p.id === page!.id} onClick={() => go(p.route)}>
                {p.access[1].name}
              </button>
            ))}
          </div>
        )}
        {home ? <h1>{map.home.title}</h1> : page ? <PageView key={`${view.version ?? ''}/${page.id}`} page={page} target={target} /> : <h1>{map.notFound.title}</h1>}
      </main>
    </WorldCtx.Provider>
  )
}

/* ─────────────────────────────────────────────────────────── API calls */

interface Reply {
  ok: boolean
  body: Record<string, unknown> | null
  message: string
}

function useCall() {
  const { map, view, context, actorSent } = useWorld()
  return useCallback(
    async (op: Operation, identifier: string | null, args: Record<string, unknown>): Promise<Reply> => {
      let path = op.http.path.replace('{tenant}', encodeURIComponent(context.tenant === '' ? 'default' : context.tenant))
      if (op.identifier) path = path.replace(`{${op.identifier.param}}`, encodeURIComponent(identifier ?? ''))
      const headers: Record<string, string> = {}
      const actor = actorSent()
      if (map.context.actor && actor !== '') headers['X-Actor'] = actor
      if (view.version !== null) headers['X-Api-Version'] = view.version
      const bodiless = op.http.method === 'GET' || op.http.method === 'DELETE'
      let url = path
      let body: string | undefined
      if (bodiless) {
        const q = new URLSearchParams()
        for (const [k, v] of Object.entries(args)) q.append(k, String(v))
        if ([...q].length > 0) url += `?${q.toString()}`
      } else {
        headers['Content-Type'] = 'application/json'
        body = JSON.stringify(args)
      }
      try {
        const r = await fetch(url, { method: op.http.method, headers, body })
        const json = (await r.json()) as Record<string, unknown>
        if (json && json.ok === true) return { ok: true, body: json, message: '' }
        const e = json?.error
        const code = typeof e === 'string' ? e : e && typeof e === 'object' ? String((e as { code?: unknown }).code) : ''
        return { ok: false, body: json, message: map.errors[code] ?? map.errorUnknown }
      } catch {
        return { ok: false, body: null, message: map.errorUnknown }
      }
    },
    [map, view, context.tenant, actorSent],
  )
}

/* ─────────────────────────────────────────────────────────── page */

type Outcome = { kind: 'success'; op: Operation; body: Record<string, unknown> } | { kind: 'refusal'; message: string } | null
type Detail = { state: 'empty' } | { state: 'loading' } | { state: 'ok'; body: Record<string, unknown> } | { state: 'refusal'; message: string }

function PageView({ page, target }: { page: Page; target: string | null }) {
  const { map, view, go, defect } = useWorld()
  const call = useCall()
  const operations = view.operations.filter((o) => o.page === page.id)
  const detailOp = operations.find((o) => o.kind === 'detail')
  const [outcome, setOutcome] = useState<Outcome>(null)
  const [detail, setDetail] = useState<Detail>({ state: 'empty' })
  const [tick, setTick] = useState(0)
  const [search, setSearch] = useState(target ?? '')
  const latest = useRef(0)
  const brokenDeepLink = useRef(defect('broken-deep-link') && target !== null)

  // Detail loading: on every selection, and on every refresh request.
  useEffect(() => {
    if (!detailOp || target === null || brokenDeepLink.current) {
      latest.current += 1
      setDetail({ state: 'empty' })
      return
    }
    const rank = ++latest.current
    void call(detailOp, target, {}).then((r) => {
      if (rank !== latest.current) return
      setDetail(r.ok && r.body ? { state: 'ok', body: r.body } : { state: 'refusal', message: r.message })
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target, tick, detailOp?.op])

  // Injected defect: a deep link opened directly loses its record.
  useEffect(() => {
    if (brokenDeepLink.current) {
      brokenDeepLink.current = false
      window.history.replaceState(null, '', page.route)
      go(page.route)
    }
  }, [go, page.route])

  const select = (e: FormEvent) => {
    e.preventDefault()
    if (!page.target || search === '') return
    setOutcome(null)
    setDetail({ state: 'loading' })
    go(page.target.route.replace(`{${page.target.arg}}`, encodeURIComponent(search)))
    setTick((t) => t + 1)
  }

  return (
    <>
      <h1>{page.title}</h1>
      {page.target && (
        <form aria-label={page.target.form} onSubmit={select}>
          <label htmlFor="record-lookup">{page.target.label}</label>
          <input id="record-lookup" type="text" value={search} onChange={(e) => setSearch(e.target.value)} />
          <button type="submit" disabled={search === '' && !defect('button-never-disabled')}>
            {page.target.button}
          </button>
        </form>
      )}
      {page.detail && (
        <section aria-label={page.detail.region}>
          {detail.state === 'ok' && <ResultView result={page.detail.result} body={detail.body} />}
          {detail.state === 'refusal' && (
            <p role="alert" aria-label={map.outcome.detailAlert}>
              {detail.message}
            </p>
          )}
        </section>
      )}
      {operations
        .filter((o) => o.kind === 'form')
        .map((o) => (
          <OperationForm
            key={o.op}
            op={o}
            target={target}
            onStart={() => setOutcome(null)}
            onOutcome={(x) => {
              setOutcome(defect('silent-error') && x?.kind === 'refusal' ? null : x)
              if (x?.kind === 'success' && o.refreshesDetail && !defect('stale-detail')) setTick((t) => t + 1)
            }}
          />
        ))}
      {outcome?.kind === 'success' && (
        <section role="status" aria-label={map.outcome.status}>
          <h2>{outcome.op.success}</h2>
          <ResultView result={outcome.op.result} body={outcome.body} />
        </section>
      )}
      {outcome?.kind === 'refusal' && (
        <p role="alert" aria-label={map.outcome.alert}>
          {outcome.message}
        </p>
      )}
    </>
  )
}

/* ─────────────────────────────────────────────────────────── form */

function OperationForm({ op, target, onStart, onOutcome }: { op: Operation; target: string | null; onStart: () => void; onOutcome: (o: Outcome) => void }) {
  const { defect } = useWorld()
  const call = useCall()
  const form = op.form!
  const [values, setValues] = useState<Record<string, string>>({})
  const [stepIndex, setStepIndex] = useState(0)
  const [dialog, setDialog] = useState(false)
  const [sending, setSending] = useState(false)
  const titleId = useId()
  const step = form.steps[stepIndex]

  const complete = (fields: Field[]) =>
    fields.every((f) => {
      const text = values[f.arg] ?? ''
      if (text === '') return !f.required
      return typed(text, f.type) !== null
    })
  const needsTarget = op.identifier?.from === 'target'
  const ready = defect('button-never-disabled') || (complete(step.fields) && (!needsTarget || target !== null))

  const send = async () => {
    const args: Record<string, unknown> = {}
    let identifier = needsTarget ? target : null
    for (const s of form.steps) {
      for (const f of s.fields) {
        const v = typed(values[f.arg] ?? '', f.type)
        if (v === undefined || v === null) continue
        if (f.inPath) identifier = String(v)
        else args[f.arg] = v
      }
    }
    onStart()
    setSending(true)
    const r = await call(op, identifier, args)
    setSending(false)
    setStepIndex(0)
    onOutcome(r.ok && r.body ? { kind: 'success', op, body: r.body } : { kind: 'refusal', message: r.message })
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!ready || sending) return
    if (step.next) {
      setStepIndex(stepIndex + 1)
      return
    }
    if (op.confirm && !defect('no-confirmation')) setDialog(true)
    else void send()
  }

  return (
    <>
      <form aria-label={form.name} onSubmit={submit}>
        <h2>{form.name}</h2>
        {step.fields.map((f) => (
          <FieldInput key={f.arg} field={f} value={values[f.arg] ?? ''} onChange={(v) => setValues((x) => ({ ...x, [f.arg]: v }))} />
        ))}
        <button type="submit" disabled={!ready || sending}>
          {step.next ?? form.submit}
        </button>
      </form>
      {dialog && op.confirm && (
        <div role="dialog" aria-modal="true" aria-labelledby={titleId}>
          <h2 id={titleId}>{op.confirm.title}</h2>
          <button
            type="button"
            onClick={() => {
              setDialog(false)
              void send()
            }}
          >
            {op.confirm.confirm}
          </button>
          <button type="button" onClick={() => setDialog(false)}>
            {op.confirm.cancel}
          </button>
        </div>
      )}
    </>
  )
}

function FieldInput({ field, value, onChange }: { field: Field; value: string; onChange: (v: string) => void }) {
  const id = useId()
  const hintId = useId()
  return (
    <p>
      <label htmlFor={id}>{field.label}</label>
      {field.type === 'choice' ? (
        <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
          <option value=""></option>
          {(field.options ?? []).map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      ) : (
        <input
          id={id}
          type={field.type === 'integer' ? 'number' : 'text'}
          step={field.type === 'integer' ? 1 : undefined}
          value={value}
          aria-describedby={field.hint ? hintId : undefined}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      {field.hint && <small id={hintId}> {field.hint}</small>}
    </p>
  )
}

/* ─────────────────────────────────────────────────────────── result */

function ResultView({ result, body }: { result: Result; body: Record<string, unknown> }) {
  const { rendering } = useWorld()
  const fields = result.fields.filter((f) => read(body, f.path) !== undefined)
  const tables: ReactNode[] = []
  for (const t of result.tables) {
    if (t.parent) {
      const parents = read(body, t.parent.path)
      if (!Array.isArray(parents)) continue
      for (const p of parents as Record<string, unknown>[]) {
        const rows = read(p, t.path)
        if (Array.isArray(rows)) tables.push(<TableView key={`${t.name}/${String(p[t.parent.key])}`} table={t} name={t.name.replace('{key}', String(p[t.parent.key]))} rows={rows} />)
      }
    } else {
      const rows = read(body, t.path)
      if (Array.isArray(rows)) tables.push(<TableView key={`${t.name}/${t.path}`} table={t} name={t.name} rows={rows} />)
    }
  }
  return (
    <>
      <dl>
        {fields.map((f) => {
          const owner = f.path.includes('.') ? read(body, f.path.slice(0, f.path.lastIndexOf('.'))) : body
          return (
            <div key={f.path}>
              <dt>{f.label}</dt>
              <dd>{display(read(body, f.path), f, owner, rendering)}</dd>
            </div>
          )
        })}
      </dl>
      {tables}
    </>
  )
}

function TableView({ table, name, rows }: { table: ResultTable; name: string; rows: unknown[] }) {
  const { rendering } = useWorld()
  return (
    <table aria-label={name}>
      <thead>
        <tr>
          {table.columns.map((c) => (
            <th key={c.label} scope="col">
              {c.label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={i}>
            {table.columns.map((c) => (
              <td key={c.label}>{display(table.scalar ? row : read(row, c.path), c, row, rendering)}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
}
