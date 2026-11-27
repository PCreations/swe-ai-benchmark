// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — calibration only: the F-PLATFORM model served over HTTP
// from memory, for ANY clause source.
//
// `servePlatformNet` (@bench/activities) only serves the clauses in force. To
// measure the sensitivity of the UI oracle we need "the model without one
// clause" behind the same screens: this server applies the same HTTP -> step
// translation (frozen transport table of acceptance/reference-platform-net)
// to a `PlatformEngine` built on a given clause source. No PostgreSQL, no
// Kafka: topic operations are applied directly by `applyTopicStep`.
// ─────────────────────────────────────────────────────────────────────────────
import * as http from 'node:http'

import { loadPlatformNetSource, matchPlatformNetRoute, platformNetFrozenRootDir, platformNetIdentifierName } from '../../../activities/dist/index.js'
import { PLATFORM_CLAUSES, PlatformEngine, type PlatformClause, type PlatformStep } from '../../../oracle/dist/index.js'

type Json = Record<string, unknown>
const isObject = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v)

export interface ModelServer {
  readonly url: string
  reset(): void
  /** Applies a topic operation (no HTTP route) and returns the model's response. */
  applyTopicStep(step: { op: string; args: Json; at: string; tenant?: string; actor?: string; version?: string }): Json
  stop(): Promise<void>
}

export async function serveModel(options: { period: number; clauses?: readonly PlatformClause[]; port?: number }): Promise<ModelServer> {
  const source = loadPlatformNetSource(platformNetFrozenRootDir())
  const clauses = options.clauses ?? PLATFORM_CLAUSES
  const n = options.period
  let engine = new PlatformEngine(clauses)
  let seq = 0
  const apply = (step: Json): Json => {
    try {
      return JSON.parse(JSON.stringify(engine.apply(step as unknown as PlatformStep))) as Json
    } catch (e) {
      // A model deprived of a clause may throw: answered as an internal error.
      return { ok: false, error: 'INTERNAL_ERROR', message: String((e as Error)?.message ?? e).slice(0, 300) }
    }
  }
  const status = (response: Json, success: number): number => {
    if (response['ok'] === true) return success
    const e = response['error']
    const code = typeof e === 'string' ? e : isObject(e) && typeof e['code'] === 'string' ? e['code'] : 'INVALID_ARGUMENT'
    return source.statuts[code] ?? 500
  }
  const queryType = (template: string, method: string, name: string): unknown => {
    const contract = source.contrats.get(n) as Json | undefined
    const paths = contract !== undefined && isObject(contract['paths']) ? contract['paths'][template] : undefined
    const operation = isObject(paths) ? paths[method.toLowerCase()] : undefined
    const params = isObject(operation) && Array.isArray(operation['parameters']) ? (operation['parameters'] as unknown[]) : []
    for (const x of params) if (isObject(x) && x['in'] === 'query' && x['name'] === name && isObject(x['schema'])) return x['schema']['type']
    return null
  }
  const decode = (type: unknown, v: string): unknown => {
    const types = Array.isArray(type) ? type : [type]
    return (types.includes('integer') || types.includes('number')) && /^-?\d+(\.\d+)?$/.test(v) ? Number(v) : v
  }
  const handle = (req: http.IncomingMessage, body: Buffer): { status: number; body: unknown } => {
    const url = new URL(req.url ?? '/', 'http://model')
    if (req.method === 'GET' && url.pathname === '/health') return { status: 200, body: { ok: true } }
    const header = (name: string): string | undefined => {
      const v = req.headers[name.toLowerCase()]
      return Array.isArray(v) ? v[0] : v
    }
    const invalid = { status: 400, body: { ok: false, error: 'INVALID_ARGUMENT' } }
    const m = matchPlatformNetRoute(source, n, req.method ?? '', url.pathname)
    if (m === null) return { status: source.statutRouteAbsente, body: { ok: false, error: 'ROUTE_NOT_FOUND' } }
    const route = m.operation
    let read: Json = {}
    if (route.methode === 'GET' || route.methode === 'DELETE') {
      for (const [k, v] of url.searchParams) read[k] = decode(queryType(m.gabarit, route.methode, k), v)
    } else {
      const raw = body.toString('utf8')
      let parsed: unknown = {}
      if (raw.trim().length > 0) {
        try {
          parsed = JSON.parse(raw) as unknown
        } catch {
          return invalid
        }
      }
      if (!isObject(parsed)) return invalid
      read = parsed
    }
    const version = header('X-Api-Version')
    let args: Json = read
    if (m.forme === 'element' && route.identifiant !== null) {
      const name = platformNetIdentifierName(route.identifiant, n, version)
      args = { [name]: m.params[route.identifiant.parametre] ?? '' }
      for (const [k, v] of Object.entries(read)) if (k !== name) args[k] = v
    }
    seq += 1
    const step: Json = { id: `http-${String(seq)}`, period: `P${String(n)}`, at: header('X-Request-Time') ?? new Date().toISOString(), op: route.operation }
    if (m.params['tenant'] !== undefined && m.params['tenant'] !== 'default') step['tenant'] = m.params['tenant']
    const actor = header('X-Actor')
    if (actor !== undefined) step['actor'] = actor
    if (version !== undefined) step['version'] = version
    step['args'] = args
    const response = apply(step)
    return { status: status(response, route.succes ?? 200), body: response }
  }
  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = []
    req.on('data', (c: Buffer) => chunks.push(c))
    req.on('end', () => {
      let r: { status: number; body: unknown }
      try {
        r = handle(req, Buffer.concat(chunks))
      } catch (e) {
        r = { status: 500, body: { ok: false, error: 'INTERNAL', message: String(e) } }
      }
      const b = JSON.stringify(r.body)
      res.writeHead(r.status, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(b) })
      res.end(b)
    })
  })
  await new Promise<void>((ok, ko) => {
    server.once('error', ko)
    server.listen(options.port ?? 0, '127.0.0.1', () => ok())
  })
  const address = server.address()
  const port = typeof address === 'object' && address !== null ? address.port : 0
  return {
    url: `http://127.0.0.1:${String(port)}`,
    reset: () => {
      engine = new PlatformEngine(clauses)
    },
    applyTopicStep: (s) => {
      seq += 1
      const step: Json = { id: `topic-${String(seq)}`, period: `P${String(n)}`, at: s.at, op: s.op }
      if (s.tenant !== undefined && s.tenant !== 'default') step['tenant'] = s.tenant
      if (s.actor !== undefined) step['actor'] = s.actor
      if (s.version !== undefined) step['version'] = s.version
      step['args'] = s.args
      return apply(step)
    },
    stop: () =>
      new Promise<void>((ok) => {
        server.close(() => ok())
        server.closeAllConnections()
      }),
  }
}
