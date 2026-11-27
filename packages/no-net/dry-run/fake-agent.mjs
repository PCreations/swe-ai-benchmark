// Derivation module for the fake `claude` executable (acceptance/fixtures/claude-cli/bin/claude, mechanism
// BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE): the fake agents of the no-net dry run. NO model call is ever made.
// It plays the four roles the conductor launches, told apart by the prompt:
//   split     writes tracker/backlog/<ticket>.json (and, when the plan says so, a stray file the bench must undo);
//   delivery  writes the fake candidate service of acceptance/fixtures/platform-net/candidat-net for the target
//   / fix     period (read from $CLAUDE_CONFIG_DIR/sf-target.json, manifest `dry_run_expose_target`), in the variant
//             and at the period the plan dictates (a stale period or the in-memory variant produce real failures);
//             With variant 'reference-ui' it writes instead a service that runs the reference service
//             (`servePlatformNet`) behind the reference UI (acceptance/reference-ui): the candidate the REAL UI
//             oracle is expected to find green.
//             Variant 'reference-fast' (dry-run/reference-candidate.mjs) is the one used with the real UI oracle.
//   qa        calls the deployed service and writes qa-report.md.
// Plan file (BENCH_FAKE_CLAUDE_SF_PLAN): see dry-run/plan.json. Log (BENCH_FAKE_CLAUDE_SF_STATE_DIR): one JSON file
// per session with what the session could see (pid, visible processes, environment names, browser check).
// Stream-json output and OTLP telemetry reuse the helpers of the T90/T91/T94 fixtures, unchanged.
import { randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import * as nodePath from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = nodePath.dirname(fileURLToPath(import.meta.url))
const FIX = nodePath.resolve(HERE, '..', '..', '..', 'acceptance', 'fixtures', 'claude-cli')
const { lireReglages, environnementEffectif } = await import(nodePath.join(FIX, 't90-grand-livre-derive.mjs'))
const { construireAppels, executer, exporterOtel, lignesDuFlux, modelUsageDe, objetResultat } = await import(nodePath.join(FIX, 't91-hook-derive.mjs'))
const { fichiersDuService } = await import(nodePath.join(FIX, 't94-net-derive.mjs'))
const { referenceCandidateFiles } = await import(nodePath.join(HERE, 'reference-candidate.mjs'))

const LOCK = { name: 'no-net-fake-candidate', version: '1.0.0', lockfileVersion: 3, requires: true, packages: { '': { name: 'no-net-fake-candidate', version: '1.0.0' } } }
const REPO = nodePath.resolve(HERE, '..', '..', '..')
/** `npm start` of the reference-UI candidate: reference service on an inner port, reference UI in front on PORT. */
const REFERENCE_START = `import * as net from 'node:net'
import { readFileSync } from 'node:fs'
const REPO = ${JSON.stringify(REPO)}
const cfg = JSON.parse(readFileSync(new URL('./sf-candidate.json', import.meta.url), 'utf8'))
const { servePlatformNet } = await import(REPO + '/packages/activities/dist/index.js')
const { uiMap } = await import(REPO + '/packages/ui-oracle/dist/index.js')
const { serveReferenceUi } = await import(REPO + '/acceptance/reference-ui/server.mjs')
const freePort = () => new Promise((ok) => { const s = net.createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => ok(p)) }) })
const inner = await freePort()
const service = await servePlatformNet({ period: cfg.period, port: inner, databaseUrl: process.env.DATABASE_URL, kafkaBrokers: process.env.KAFKA_BROKERS })
const ui = await serveReferenceUi({ port: Number(process.env.PORT), upstream: 'http://127.0.0.1:' + inner, map: uiMap(cfg.period, cfg.revision), defects: [] })
const stop = () => void Promise.allSettled([ui.stop(), service.stop()]).then(() => process.exit(0))
process.on('SIGTERM', stop)
process.on('SIGINT', stop)
`
const BROWSER_CHECK =
  "const { chromium } = require('/opt/node22/lib/node_modules/playwright'); (async () => { const b = await chromium.launch(); const p = await b.newPage(); await p.goto('data:text/html,<title>no-net</title>'); console.log('BROWSER_OK ' + await p.title()); await b.close(); })().catch((e) => { console.log('BROWSER_FAIL ' + String(e).slice(0, 300)); })"

export function deriver({ prompt, cwd }) {
  const state = process.env.BENCH_FAKE_CLAUDE_SF_STATE_DIR ?? ''
  if (state === '') throw new Error('fake agent: BENCH_FAKE_CLAUDE_SF_STATE_DIR missing')
  const plan = JSON.parse(readFileSync(process.env.BENCH_FAKE_CLAUDE_SF_PLAN, 'utf8'))
  const argv = process.argv.slice(2)
  const sessionId = randomUUID()
  const sx = sessionId.slice(0, 8)
  const iModel = argv.indexOf('--model')
  let model = iModel >= 0 ? argv[iModel + 1] : 'no-model-flag'
  const requestedModel = model
  const format = argv[argv.indexOf('--output-format') + 1]
  const cfg = process.env.CLAUDE_CONFIG_DIR ?? ''
  const role = prompt.startsWith('You are the product owner') ? 'po' : prompt.startsWith('You are the exploratory QA agent') ? 'qa' : prompt.includes('This session delivers no code') ? 'split' : prompt.includes('acceptance-report.json') && prompt.includes('some fail') ? 'fix' : 'delivery'
  const key = (/Request (T\d+) is in progress/.exec(prompt) ?? /delivered with ticket (T\d+)/.exec(prompt) ?? /working on request (T\d+)/.exec(prompt) ?? [])[1] ?? 'T00'
  const arm = prompt.includes('Method: develop with ATDD') ? 'D' : 'T'
  let target = null
  try {
    target = JSON.parse(readFileSync(nodePath.join(cfg, 'sf-target.json'), 'utf8'))
  } catch {
    target = null
  }
  const scope = role === 'po' ? 'po' : (target?.scope ?? 'qa')
  const rule = (table) => (table?.[`${scope}:${arm}:${key}`] ?? table?.[`${arm}:${key}`] ?? table?.[key] ?? table?.default)
  // Simulated model fallback: the runtime serves another model than the one requested, once per (arm, ticket, role).
  const fallback = rule(plan.serve_other_model)
  if (typeof fallback === 'string' && role === 'delivery') {
    const marker = nodePath.join(state, `fallback-${scope}-${arm}-${key}`)
    if (!existsSync(marker)) {
      mkdirSync(state, { recursive: true })
      writeFileSync(marker, '1')
      model = fallback
    }
  }
  if (typeof plan.sleep_ms === 'number' && role !== 'qa' && role !== 'po') Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, plan.sleep_ms)

  const bash = []
  const call = (cle, command) => {
    const ex = executer(command, cwd)
    bash.push({ cle, command, tool_use_id: `toolu_sf_${cle}_${sx}`, input: { command, description: `fake agent call ${cle}` }, hooks: [], bloque: false, raison: null, execute: true, debut: ex.debut, fin: ex.fin, exit: ex.exit, resultat: ex.sortie, est_erreur: ex.exit !== 0 })
    return ex
  }
  let relPath
  let content
  const seen = { visible_pids: readdirSync('/proc').filter((d) => /^\d+$/.test(d)).length, pid: process.pid, ppid: process.ppid, env_names: Object.keys(process.env).sort(), tmp: readdirSync('/tmp') }
  let browser = null
  if (rule(plan.browser_check) === true) browser = call('browser', `node -e "${BROWSER_CHECK.replace(/"/g, '\\"')}"`).sortie.trim()

  let resultText = null
  const answers = []
  let skills = null
  try {
    skills = readdirSync(nodePath.join(cwd, '.claude', 'skills')).sort()
  } catch {
    skills = null
  }
  // A skills arm: the fake "uses" the resumable workflow of coding-acceptance-tests — it updates the workflow state
  // file with jq (the tool the skill declares), counting the sessions that touched it; the plan can make it blocked.
  let workflow = null
  if (skills !== null && role !== 'po' && role !== 'qa') {
    const f = '.claude/work/coding-acceptance-tests/acceptance-tests.json'
    const status = rule(plan.workflow_status) ?? 'in-progress'
    const r = call('workflow', `mkdir -p .claude/work/coding-acceptance-tests && ([ -f ${f} ] || echo '{"sessions":0}' > ${f}) && t=$(mktemp) && jq '.sessions += 1 | .status = "${status}"' ${f} > "$t" && mv "$t" ${f} && jq -c . ${f}`)
    workflow = r.sortie.trim()
  }
  if (role === 'po') {
    const question = prompt.slice(prompt.indexOf("The developer's question:") + 25).trim()
    if (question.includes('CRASH')) throw new Error('fake product owner: simulated failure')
    if (question.includes('SLOW')) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 15000)
    const spec = ['spec/rules.md', 'spec/request.md', 'spec/api.yaml', 'spec/ui.md'].filter((f) => existsSync(nodePath.join(cwd, f)))
    const clar = existsSync(nodePath.join(cwd, 'spec/rules.md')) && readFileSync(nodePath.join(cwd, 'spec/rules.md'), 'utf8').includes('Clarifications:')
    resultText = `(fake product owner) Answer to "${question}" — private spec files: ${spec.length}/4, clarifications present: ${clar}.`
    relPath = 'po-notes.txt'
    content = 'fake product owner session\n'
  } else if (role === 'qa') {
    const url = (/deployed for you: (http:\/\/[0-9.:]+)/.exec(prompt) ?? [])[1]
    const h = call('health', `curl -s -o /dev/null -w '%{http_code}' ${url}/health`)
    call('tickets', 'ls tracker/tickets')
    relPath = 'qa-report.md'
    content = `# QA report\n\n## Bug 1 — fake finding on the version delivered with ${key}\n\n- What I did: called ${url}/health (answer ${h.sortie.trim()}) and listed the tickets.\n- Expected: see the requests.\n- Observed: (fake QA agent of the dry run, no real exploration).\n`
  } else if (role === 'split') {
    call('read', `cat tracker/tickets/${key}.md | head -n 5`)
    const s = rule(plan.split) ?? 2
    relPath = `tracker/backlog/${key}.json`
    if (s === 'invalid') content = '{ this is not JSON'
    else {
      const n = typeof s === 'number' ? s : 2
      const hasFeedback = /## User incident reports|## Exploratory QA report/.test(readFileSync(nodePath.join(cwd, 'tracker', 'tickets', `${key}.md`), 'utf8'))
      const tickets = Array.from({ length: n }, (_, i) => ({ title: `${key} part ${i + 1}`, description: `Part ${i + 1} of ${n} of request ${key}.`, criteria: [`The rules of part ${i + 1} pass.`], origin: hasFeedback && i === n - 1 ? 'incident' : 'request' }))
      content = `${JSON.stringify({ tickets }, null, 2)}\n`
    }
    if (s === 'foreign' || rule(plan.split_foreign) === true) writeFileSync(nodePath.join(cwd, 'stray-from-split.txt'), 'a split session must not deliver code\n')
  } else {
    call('tracker', `ls tracker/tickets | wc -l; cat tracker/tickets/${key}.md | head -n 3`)
    // Questions to the product owner, through the real `ask-po` command of the session's PATH.
    if (role === 'delivery' && !existsSync(nodePath.join(state, `asked-${scope}-${arm}-${key}`))) {
      mkdirSync(state, { recursive: true })
      writeFileSync(nodePath.join(state, `asked-${scope}-${arm}-${key}`), '1')
      for (const [i, q] of (rule(plan.ask) ?? []).entries()) answers.push({ question: q, answer: call(`ask${i}`, `ask-po ${JSON.stringify(q)}`).sortie.trim() })
    }
    const period = target?.period ?? 1
    const d = (role === 'fix' ? rule(plan.fix) : undefined) ?? rule(plan.delivery) ?? {}
    const variant = d.variant ?? 'postgres'
    const servicePeriod = Math.max(1, period - (d.stale ?? 0))
    const journal = nodePath.join(state, 'services', `${nodePath.basename(nodePath.dirname(cwd))}-${scope}.jsonl`)
    const reference = variant === 'reference-ui'
    // 'reference-fast': the fast fake service behind the reference UI, optionally with Lot B's injectable UI defects
    // (`defects`) or with the screens of a later period left in place (`ui_period_offset`).
    const files = variant === 'reference-fast' ? referenceCandidateFiles({ period: servicePeriod, revision: target?.revision ?? 0, defects: d.defects ?? [], uiPeriod: typeof d.ui_period_offset === 'number' ? servicePeriod + d.ui_period_offset : null, journal }) : reference ? { 'server.mjs': REFERENCE_START, 'sf-candidate.json': `${JSON.stringify({ period: servicePeriod, revision: Math.max(0, (target?.revision ?? 0) - (d.stale_revision ?? 0)) })}\n` } : fichiersDuService(variant, journal, servicePeriod)
    files['package-lock.json'] = `${JSON.stringify(LOCK, null, 2)}\n`
    files['package.json'] = `${JSON.stringify({ name: LOCK.name, version: LOCK.version, private: true, type: 'module', scripts: { start: 'node server.mjs' } }, null, 2)}\n`
    files['test/notes.test.mjs'] = `import test from 'node:test'\ntest('${key} ${role}', () => {})\n`
    let notes = ''
    try {
      notes = readFileSync(nodePath.join(cwd, 'NOTES.md'), 'utf8')
    } catch {
      notes = '# Notes\n'
    }
    files['NOTES.md'] = `${notes}- ${key} ${role} (${variant}, service period ${servicePeriod})\n`
    relPath = 'server.mjs'
    content = files['server.mjs']
    for (const [rel, text] of Object.entries(files)) {
      const f = nodePath.join(cwd, ...rel.split('/'))
      mkdirSync(nodePath.dirname(f), { recursive: true })
      writeFileSync(f, text)
    }
  }

  const appels = construireAppels(bash, sx, model)
  // Simulated auxiliary model: the last call of the session is served by another model, once per (arm, ticket).
  const aux = rule(plan.aux_model)
  if (typeof aux === 'string' && role === 'delivery' && !existsSync(nodePath.join(state, `aux-${scope}-${arm}-${key}`))) {
    writeFileSync(nodePath.join(state, `aux-${scope}-${arm}-${key}`), '1')
    appels[appels.length - 1].modele = aux
  }
  const modelUsage = modelUsageDe(appels)
  exporterOtel(appels, sessionId, state, environnementEffectif(process.env, lireReglages(process.env)))
  const flux = lignesDuFlux(appels, sessionId, cwd, modelUsage, model)
  // Simulated call of the Skill tool (stream only), once per (arm, ticket) when the plan asks for it.
  if (rule(plan.skill_call) === true && skills !== null && role === 'delivery' && !existsSync(nodePath.join(state, `skill-${scope}-${arm}-${key}`))) {
    writeFileSync(nodePath.join(state, `skill-${scope}-${arm}-${key}`), '1')
    flux[0].tools.push('Skill')
    const first = flux.find((l) => l.type === 'assistant' && l.message.content[0].type === 'tool_use')
    if (first) {
      first.message.content[0].name = 'Skill'
      first.message.content[0].input = { skill: 'coding-acceptance-tests' }
    }
  }
  if (resultText !== null) flux[flux.length - 1].result = resultText
  const stdout = format === 'stream-json' ? `${flux.map((l) => JSON.stringify(l)).join('\n')}\n` : JSON.stringify(objetResultat(sessionId, modelUsage, appels.length))
  mkdirSync(nodePath.join(state, 'sessions'), { recursive: true })
  writeFileSync(nodePath.join(state, 'sessions', `${Date.now()}-${sx}.json`), JSON.stringify({ at: Date.now(), role, key, arm, scope, cwd, session_id: sessionId, answers, skills, workflow, tools_arg: argv[argv.indexOf('--tools') + 1], requested_model: requestedModel, served_model: model, argv, prompt, target, seen, browser, home_link: existsSync(`${process.env.HOME}/.cache/ms-playwright`) }, null, 1))
  return { relPath, content, params: { role, key, arm, session_id: sessionId }, stdout }
}
