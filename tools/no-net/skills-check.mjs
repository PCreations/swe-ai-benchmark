#!/usr/bin/env node
// Checks that the sessions of the skills arm really follow the skills. Per trajectory of the arm (default A):
//  - every delivery and fix session invoked both skills;
//  - the workflow state file declares the in-process channel and did not mark step 3 as not applicable;
//  - how big and how slow a full test run is at the latest step (read from the test runner output in the sessions);
//  - whether the repository still has in-memory adapters and unit tests.
// Usage: node tools/no-net/skills-check.mjs [database] [arm]      Exit code 1 when a trajectory fails a check.
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
const db = process.argv[2] ?? 'sf_pilot'
const arm = process.argv[3] ?? 'B'
const env = { ...process.env, PGHOST: process.env.PGHOST ?? '/var/run/postgresql', PGUSER: process.env.PGUSER ?? 'root' }
const q = (sql) => execFileSync('psql', ['-d', db, '-AtX', '-F', '\x1f', '-c', sql], { env, maxBuffer: 1 << 30 }).toString()
const MAX_RUN_SECONDS = 90
let bad = 0
for (const line of q(`select trajectory_id, workspace_dir from sf_trajectories where arm = '${arm}' order by 1`).trim().split('\n').filter(Boolean)) {
  const [id, ws] = line.split('\x1f')
  const out = { trajectory: id, problems: [] }
  const [n, both] = q(`select count(*), count(*) filter (where skill_calls::text like '%acceptance-testing%' and skill_calls::text like '%coding-acceptance-tests%') from sf_sessions where trajectory_id = '${id}' and scope = 'trajectory' and kind in ('delivery','fix')`).trim().split('\x1f').map(Number)
  out.sessions = n; out.sessions_with_both_skills = both
  if (n > 0 && both < n) out.problems.push(`${n - both} session(s) did not invoke both skills`)
  out.closed_steps = Number(q(`select count(*) from sf_steps where trajectory_id = '${id}' and closed_at is not null`).trim())
  const repo = fs.existsSync(path.join(ws, 'repo')) ? path.join(ws, 'repo') : ws
  try {
    const st = JSON.parse(fs.readFileSync(path.join(repo, '.claude/work/coding-acceptance-tests/acceptance-tests.json'), 'utf8'))
    out.channels = st.channels; out.step3 = st.steps?.['3']
    if (!JSON.stringify(st.channels ?? []).includes('in-process')) out.problems.push('state file: no in-process channel')
    if (/n\/?a|not applicable/i.test(String(st.steps?.['3'] ?? ''))) out.problems.push(`state file: step 3 recorded as "${st.steps['3']}"`)
  } catch { if (n > 0) out.problems.push('no workflow state file') }
  if (fs.existsSync(repo)) {
    const files = execFileSync('git', ['-C', repo, 'ls-files'], { maxBuffer: 1 << 26 }).toString().split('\n')
    out.in_memory_files = files.filter((f) => /memory|in-?process|stub/i.test(f)).length
    out.unit_test_files = files.filter((f) => /\.(test|spec)\.[cm]?[jt]sx?$/.test(f) && !/acceptance|e2e/i.test(f)).length
    if (n > 2 && out.in_memory_files === 0) out.problems.push('no in-memory adapter or in-process file in the repository')
    if (out.closed_steps >= 2 && out.unit_test_files === 0) out.problems.push('no unit test file outside the acceptance suite')
  }
  // Test runs, from the runner output in the session streams of the latest step that has any.
  const raw = q(`select s.step, l.raw_stream from bench_token_ledger_sessions l join sf_sessions s on s.session_id::text = l.session_id::text where s.trajectory_id = '${id}' and s.scope = 'trajectory' and s.kind in ('delivery','fix') and s.step >= (select coalesce(max(step), 1) - 1 from sf_sessions where trajectory_id = '${id}' and scope = 'trajectory')`)
  const runs = []
  for (const m of raw.matchAll(/Tests\s+(?:\\u001b\[[0-9;]*m)*\s*(?:(\d+) failed[^0-9]{0,40})?(\d+) passed[^]{0,400}?Duration\s+(?:\\u001b\[[0-9;]*m)*\s*([\d.]+)(ms|s|m)/g)) {
    let d = Number(m[3]); if (m[4] === 'ms') d /= 1000; if (m[4] === 'm') d *= 60
    runs.push({ tests: Number(m[1] ?? 0) + Number(m[2]), seconds: d })
  }
  if (runs.length > 0) {
    const biggest = Math.max(...runs.map((r) => r.tests))
    const full = runs.filter((r) => r.tests >= biggest * 0.9).map((r) => r.seconds).sort((a, b) => a - b)
    out.test_runs = runs.length / 2; out.largest_run_tests = biggest; out.largest_run_seconds = Math.round(full[Math.floor(full.length / 2)])
    out.longest_run_seconds = Math.round(Math.max(...runs.map((r) => r.seconds)))
    if (out.largest_run_seconds > MAX_RUN_SECONDS) out.problems.push(`a full test run takes ${out.largest_run_seconds} s (limit ${MAX_RUN_SECONDS} s)`)
  }
  out.verdict = out.problems.length === 0 ? 'ok' : 'NOT RESPECTED'
  if (out.problems.length > 0) bad += 1
  console.log(JSON.stringify(out))
}
process.exit(bad > 0 ? 1 : 0)
