#!/usr/bin/env node
// Serves the reference UI in front of a F-PLATFORM-NET service of one period:
// same origin, application under /app/ (static build + History API fallback),
// every other request proxied unchanged to the upstream service.
//
//   node server.mjs --period P6 [--revision 0] --upstream http://127.0.0.1:4000 [--port 4100]
//                   [--defects stale-detail,silent-error] [--ui-period P9]
//
// `--ui-period` builds the screens for another period than the service's (used
// by the calibration to leave screens of retired operations in place).
import * as fs from 'node:fs'
import * as http from 'node:http'
import * as path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const DIST = path.join(HERE, 'dist')
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml', '.map': 'application/json' }

/**
 * @param {{ port?: number, host?: string, upstream: string, map: unknown, defects?: string[] }} options
 * @returns {Promise<{ url: string, stop(): Promise<void> }>}
 */
export async function serveReferenceUi(options) {
  if (!fs.existsSync(path.join(DIST, 'index.html'))) throw new Error(`reference UI not built: run \`npm install && npm run build\` in ${HERE}`)
  const upstream = new URL(options.upstream)
  const agent = new http.Agent({ keepAlive: true })
  const mapJson = JSON.stringify(options.map)
  const configJson = JSON.stringify({ defects: options.defects ?? [] })
  const index = fs.readFileSync(path.join(DIST, 'index.html'))
  const cache = new Map()
  const send = (res, status, type, body) => {
    res.writeHead(status, { 'content-type': type, 'content-length': Buffer.byteLength(body), 'cache-control': 'no-store' })
    res.end(body)
  }
  const server = http.createServer((req, res) => {
    const url = new URL(req.url ?? '/', 'http://reference-ui')
    const p = url.pathname
    if (p === '/app' || p.startsWith('/app/')) {
      if (req.method !== 'GET' && req.method !== 'HEAD') return send(res, 405, 'text/plain', 'method not allowed')
      if (p === '/app/ui-map.json') return send(res, 200, 'application/json', mapJson)
      if (p === '/app/config.json') return send(res, 200, 'application/json', configJson)
      const rel = p.slice('/app/'.length)
      const file = path.normalize(path.join(DIST, rel))
      if (rel !== '' && path.extname(rel) !== '' && file.startsWith(DIST + path.sep)) {
        let body = cache.get(file)
        if (body === undefined && fs.existsSync(file) && fs.statSync(file).isFile()) {
          body = fs.readFileSync(file)
          cache.set(file, body)
        }
        if (body !== undefined) return send(res, 200, TYPES[path.extname(file)] ?? 'application/octet-stream', body)
        return send(res, 404, 'text/plain', 'not found')
      }
      // Any other route under /app/ is a screen of the application.
      return send(res, 200, TYPES['.html'], index)
    }
    const forward = http.request(
      { host: upstream.hostname, port: upstream.port, path: req.url, method: req.method, headers: { ...req.headers, host: upstream.host }, agent },
      (up) => {
        res.writeHead(up.statusCode ?? 502, up.headers)
        up.pipe(res)
      },
    )
    forward.on('error', () => {
      if (!res.headersSent) send(res, 502, 'application/json', JSON.stringify({ ok: false, error: 'UPSTREAM_UNAVAILABLE' }))
      else res.destroy()
    })
    req.pipe(forward)
  })
  const host = options.host ?? '127.0.0.1'
  await new Promise((ok, ko) => {
    server.once('error', ko)
    server.listen(options.port ?? 0, host, () => ok(undefined))
  })
  const address = server.address()
  const port = typeof address === 'object' && address !== null ? address.port : options.port
  return {
    url: `http://${host}:${String(port)}`,
    stop: () =>
      new Promise((ok) => {
        agent.destroy()
        server.close(() => ok(undefined))
        server.closeAllConnections()
      }),
  }
}

if (process.argv[1] !== undefined && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const arg = (name, fallback) => {
    const i = process.argv.indexOf(`--${name}`)
    return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : fallback
  }
  const period = Number(String(arg('period', process.env.PERIOD ?? 'P1')).replace(/^P/i, ''))
  const uiPeriod = Number(String(arg('ui-period', String(period))).replace(/^P/i, ''))
  const revision = Number(arg('revision', process.env.REVISION ?? '0'))
  const upstream = arg('upstream', process.env.UPSTREAM)
  if (upstream === undefined) {
    process.stderr.write('--upstream http://host:port is required\n')
    process.exit(2)
  }
  const oracle = await import(pathToFileURL(path.resolve(HERE, '..', '..', 'packages', 'ui-oracle', 'dist', 'index.js')).href)
  const defects = String(arg('defects', '')).split(',').filter((x) => x !== '')
  const s = await serveReferenceUi({ port: Number(arg('port', process.env.PORT ?? '0')), upstream, map: oracle.uiMap(uiPeriod, revision), defects })
  process.stdout.write(`reference UI ready on ${s.url}/app/ (period P${String(period)}, revision R${String(revision)}, upstream ${upstream})\n`)
  const stop = () => void s.stop().then(() => process.exit(0))
  process.on('SIGTERM', stop)
  process.on('SIGINT', stop)
}
