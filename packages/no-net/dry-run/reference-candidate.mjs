// Files of a fake candidate that the REAL UI oracle is expected to find green: the fast fake service of
// acceptance/fixtures/platform-net/candidat-net (reference engine behind HTTP, state journaled in PostgreSQL, events
// on Kafka: it passes the NET gate) with the reference UI of acceptance/reference-ui served in front of it under
// /app/. Options inject Lot B's UI defects or keep the screens of another period (retired screens left in place).
import { readFileSync } from 'node:fs'
import * as nodePath from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = nodePath.dirname(fileURLToPath(import.meta.url))
const REPO = nodePath.resolve(HERE, '..', '..', '..')
const { fichiersDuService } = await import(nodePath.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't94-net-derive.mjs'))

/** `npm start`: the fake service on an inner port (child process), the reference UI in front on PORT. */
const START = `import { spawn } from 'node:child_process'
import * as http from 'node:http'
import * as net from 'node:net'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
const REPO = ${JSON.stringify(REPO)}
const cfg = JSON.parse(readFileSync(new URL('./sf-candidate.json', import.meta.url), 'utf8'))
const { uiMap } = await import(REPO + '/packages/ui-oracle/dist/index.js')
const { serveReferenceUi } = await import(REPO + '/acceptance/reference-ui/server.mjs')
const freePort = () => new Promise((ok) => { const s = net.createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => ok(p)) }) })
const inner = await freePort()
const child = spawn(process.execPath, [fileURLToPath(new URL('./net-server.mjs', import.meta.url))], { env: { ...process.env, PORT: String(inner) }, stdio: ['ignore', 'inherit', 'inherit'] })
const health = () => new Promise((ok) => { const r = http.get({ host: '127.0.0.1', port: inner, path: '/health', timeout: 1000 }, (res) => { res.resume(); ok(res.statusCode) }); r.on('error', () => ok(0)); r.on('timeout', () => { r.destroy(); ok(0) }) })
for (let i = 0; i < 300 && (await health()) !== 200; i += 1) await new Promise((ok) => setTimeout(ok, 100))
const ui = await serveReferenceUi({ port: Number(process.env.PORT), upstream: 'http://127.0.0.1:' + inner, map: uiMap(cfg.ui_period ?? cfg.period, cfg.revision), defects: cfg.defects ?? [] })
const stop = () => { child.kill('SIGTERM'); void ui.stop().then(() => setTimeout(() => process.exit(0), 200)) }
process.on('SIGTERM', stop)
process.on('SIGINT', stop)
child.on('exit', () => process.exit(1))
`

export function referenceCandidateFiles({ period, revision = 0, defects = [], uiPeriod = null, journal }) {
  const net = fichiersDuService('postgres', journal, period)
  return {
    'server.mjs': START,
    'net-server.mjs': net['server.mjs'],
    't94-service.json': net['t94-service.json'],
    'sf-candidate.json': `${JSON.stringify({ period, revision, defects, ...(uiPeriod === null ? {} : { ui_period: uiPeriod }) })}\n`,
    'package.json': `${JSON.stringify({ name: 'no-net-reference-candidate', version: '1.0.0', private: true, type: 'module', scripts: { start: 'node server.mjs' } }, null, 2)}\n`,
    'package-lock.json': `${JSON.stringify({ name: 'no-net-reference-candidate', version: '1.0.0', lockfileVersion: 3, requires: true, packages: { '': { name: 'no-net-reference-candidate', version: '1.0.0' } } }, null, 2)}\n`,
    '.gitignore': 'node_modules/\n',
  }
}
