// All the state of the experiment: `sf_*` tables of one PostgreSQL database (the manifest's).
// The token ledger tables (`bench_token_ledger*`, NET building block) live in the same database.
import { execFileSync, spawn, type ChildProcess } from 'node:child_process'

import { ensureTokenLedgerTables } from './bricks.js'
import { dsn, jlit, lit, psql, rows } from './util.js'

export const SCHEMA = `
CREATE TABLE IF NOT EXISTS sf_manifests (
  manifest_id text PRIMARY KEY, sha256 text NOT NULL, manifest jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS sf_trajectories (
  trajectory_id text PRIMARY KEY, manifest_id text NOT NULL, arm text NOT NULL, repetition integer NOT NULL, pairing_key text NOT NULL,
  steps integer NOT NULL, status text NOT NULL DEFAULT 'running', workspace_dir text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz);
-- Head of each workspace: last persisted commit (resume: the workspace is brought back to it before any session).
CREATE TABLE IF NOT EXISTS sf_heads (
  trajectory_id text NOT NULL, scope text NOT NULL, commit_sha text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trajectory_id, scope));
-- The request of a step, as emitted (never rewritten).
CREATE TABLE IF NOT EXISTS sf_tickets (
  trajectory_id text NOT NULL, step integer NOT NULL, scope text NOT NULL DEFAULT 'trajectory', key text NOT NULL, step_type text NOT NULL,
  period integer NOT NULL, revision integer NOT NULL, entering integer NOT NULL, restored integer NOT NULL, leaving integer NOT NULL,
  routes_added integer NOT NULL, routes_removed integer NOT NULL, text text NOT NULL, sha256 text NOT NULL, text_overlay text NOT NULL,
  emitted_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, scope));
-- The split of a request into delivery tickets.
CREATE TABLE IF NOT EXISTS sf_backlogs (
  trajectory_id text NOT NULL, step integer NOT NULL, scope text NOT NULL DEFAULT 'trajectory', tickets jsonb NOT NULL, raw text,
  valid boolean NOT NULL, fallback_reason text, foreign_changes jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, scope));
-- One row per persisted agent session (never replayed).
CREATE TABLE IF NOT EXISTS sf_sessions (
  trajectory_id text NOT NULL, step integer NOT NULL, scope text NOT NULL, kind text NOT NULL, turn integer NOT NULL,
  cost_item text NOT NULL, session_id text NOT NULL, status text NOT NULL, failure_reason text, model text NOT NULL, effort text,
  prompt text NOT NULL, commit_sha text, usage jsonb NOT NULL, price_usd double precision, price_basis text NOT NULL,
  ledger_status text, served_models jsonb NOT NULL DEFAULT '[]'::jsonb, num_turns integer, duration_ms bigint NOT NULL, tracker_reads jsonb NOT NULL, skill_calls jsonb NOT NULL DEFAULT '[]'::jsonb, skills_arm boolean NOT NULL DEFAULT false,
  work_state jsonb NOT NULL DEFAULT '{}'::jsonb, workflow_status jsonb NOT NULL DEFAULT '{}'::jsonb, ledger_campaign text NOT NULL,
  attempts integer NOT NULL DEFAULT 1, started_at timestamptz NOT NULL, finished_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trajectory_id, step, scope, kind, turn));
-- One control played by the bench (acceptance, measure, blocking gate of a probe).
-- Session attempts that were NOT accepted (named error): never used by the trajectory, kept for the record and the cost.
CREATE TABLE IF NOT EXISTS sf_invalid_sessions (
  id bigserial PRIMARY KEY, trajectory_id text NOT NULL, step integer NOT NULL, scope text NOT NULL, kind text NOT NULL, turn integer NOT NULL,
  attempt integer NOT NULL, error text NOT NULL, detail text NOT NULL, requested_model text NOT NULL, served_models jsonb NOT NULL,
  session_id text, usage jsonb NOT NULL, price_usd double precision, at timestamptz NOT NULL DEFAULT now());
-- .claude/work/ of a skills arm (resumable workflow state): content after the last persisted session of a workspace.
CREATE TABLE IF NOT EXISTS sf_work_state (
  trajectory_id text NOT NULL, scope text NOT NULL, files jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trajectory_id, scope));
-- One question asked to the product owner through ask-po (answered or not). discarded: asked by a session attempt
-- that was not persisted (the session was replayed): not shown in the tracker, not counted in the caps.
CREATE TABLE IF NOT EXISTS sf_po_questions (
  id bigserial PRIMARY KEY, trajectory_id text NOT NULL, step integer NOT NULL, key text NOT NULL, asker_scope text NOT NULL, asker_kind text NOT NULL,
  asker_turn integer NOT NULL, question text NOT NULL, answer text NOT NULL, status text NOT NULL, po_turn integer, po_session_id text,
  served_models jsonb NOT NULL DEFAULT '[]'::jsonb, price_usd double precision, duration_ms bigint NOT NULL, discarded boolean NOT NULL DEFAULT false,
  asked_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS sf_controls (
  trajectory_id text NOT NULL, step integer NOT NULL, scope text NOT NULL, turn integer NOT NULL, commit_sha text NOT NULL,
  period integer NOT NULL, revision integer NOT NULL, seed text NOT NULL, build jsonb NOT NULL, http jsonb NOT NULL, routes jsonb NOT NULL,
  ui jsonb NOT NULL, ui_impl text NOT NULL, ui_scope text NOT NULL, red jsonb NOT NULL, report text, duration_ms bigint NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, scope, turn));
-- The hidden measure, never passed on: one row per clause and channel (http / ui). status: 'verified' (passed and
-- checked to the end), 'failed', or 'unverified' (ui only: nothing wrong on the screens that could be played, but the
-- sequence was incomplete or its last step had no screen: neither a failure nor a verification). A clause in force
-- that the interface sample did not replay has no ui row.
CREATE TABLE IF NOT EXISTS sf_measures (
  trajectory_id text NOT NULL, step integer NOT NULL, clause text NOT NULL, channel text NOT NULL, passed boolean NOT NULL,
  status text NOT NULL DEFAULT 'verified', detail jsonb,
  PRIMARY KEY (trajectory_id, step, clause, channel));
-- The incident draw of every clause failing at the measure of one step (one row per draw). A drawn incident is
-- attached to the first request emitted after the measure is available: emitted_step (null until then).
CREATE TABLE IF NOT EXISTS sf_incidents (
  trajectory_id text NOT NULL, step integer NOT NULL, clause text NOT NULL, seed text NOT NULL, draw double precision NOT NULL,
  probability double precision NOT NULL, drawn boolean NOT NULL, emitted boolean NOT NULL DEFAULT false, emitted_step integer, suppressed_reason text,
  channel text NOT NULL, kind text, rule_text text NOT NULL, symptom text NOT NULL, incident_id text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, clause));
-- One exploratory QA session: what it received and what it returned.
CREATE TABLE IF NOT EXISTS sf_qa (
  trajectory_id text NOT NULL, step integer NOT NULL, explored_step integer NOT NULL, explored_commit text NOT NULL, service_url text NOT NULL,
  prompt text NOT NULL, inputs jsonb NOT NULL, report text NOT NULL, report_found boolean NOT NULL, session_status text NOT NULL,
  service_restarts integer NOT NULL DEFAULT 0, deploy jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trajectory_id, step));
-- One hidden asynchronous measure of a delivered commit (label 'trajectory', 'probe-green', 'probe-next'): scheduled
-- when the step closes, played on a separate deployment in parallel with what follows, done exactly once.
CREATE TABLE IF NOT EXISTS sf_measure_runs (
  trajectory_id text NOT NULL, step integer NOT NULL, label text NOT NULL, commit_sha text NOT NULL, archive_path text NOT NULL,
  period integer NOT NULL, revision integer NOT NULL, status text NOT NULL DEFAULT 'pending', attempts integer NOT NULL DEFAULT 0,
  http_source text, ui_clauses integer, ui_selection jsonb, scheduled_at timestamptz NOT NULL DEFAULT now(), started_at timestamptz, finished_at timestamptz,
  duration_ms bigint, PRIMARY KEY (trajectory_id, step, label));
CREATE TABLE IF NOT EXISTS sf_snapshots (
  trajectory_id text NOT NULL, step integer NOT NULL, commit_sha text NOT NULL, archive_path text NOT NULL, sha256 text NOT NULL, bytes bigint NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step));
CREATE TABLE IF NOT EXISTS sf_probes (
  trajectory_id text NOT NULL, step integer NOT NULL, kind text NOT NULL, status text NOT NULL, from_commit text NOT NULL,
  fix_turns integer NOT NULL, price_usd double precision, initial_red jsonb NOT NULL, final_red jsonb NOT NULL, detail jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, kind));
-- Closing of a step: nothing of the step is replayed once this row exists.
CREATE TABLE IF NOT EXISTS sf_steps (
  trajectory_id text NOT NULL, step integer NOT NULL, key text NOT NULL, step_type text NOT NULL, period integer NOT NULL, revision integer NOT NULL,
  final_commit text NOT NULL, tickets integer NOT NULL, acceptance text NOT NULL, fix_turns integer NOT NULL, acceptance_green boolean NOT NULL,
  repo_stats jsonb NOT NULL, closed_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step));
CREATE TABLE IF NOT EXISTS sf_events (
  id bigserial PRIMARY KEY, trajectory_id text, at timestamptz NOT NULL DEFAULT now(), kind text NOT NULL, detail jsonb NOT NULL);
`

export function ensureDatabase(db: string): void {
  const exists = execFileSync('psql', ['-tAqX', '-d', dsn('postgres'), '-c', `SELECT count(*) FROM pg_database WHERE datname = ${lit(db)}`], { encoding: 'utf8' }).trim()
  if (exists !== '1') {
    try {
      execFileSync('psql', ['-tAqX', '-d', dsn('postgres'), '-c', `CREATE DATABASE "${db.replace(/"/g, '""')}"`], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] })
    } catch (e) {
      if (!/already exists|existe déjà/.test(String((e as { stderr?: string }).stderr ?? ''))) throw e
    }
  }
  // Concurrent creation by several processes: under an advisory lock.
  psql(db, `BEGIN; SELECT pg_advisory_xact_lock(hashtext('sf_schema')); ${SCHEMA} COMMIT;`)
  ensureTokenLedgerTables(db)
}

/** True when the schema is already there (a worker started by the master does not create it again). */
export function schemaReady(db: string): boolean {
  try {
    return psql(db, `SELECT count(*) FROM pg_tables WHERE tablename IN ('sf_events', 'bench_token_ledger');`) === '2'
  } catch {
    return false
  }
}

export function event(db: string, trajectoryId: string | null, kind: string, detail: unknown): void {
  psql(db, `INSERT INTO sf_events(trajectory_id, kind, detail) VALUES (${lit(trajectoryId)}, ${lit(kind)}, ${jlit(detail)});`)
}

export function head(db: string, trajectoryId: string, scope: string): string | null {
  const r = rows<{ commit_sha: string }>(db, `SELECT commit_sha FROM sf_heads WHERE trajectory_id = ${lit(trajectoryId)} AND scope = ${lit(scope)}`)
  return r[0]?.commit_sha ?? null
}

export const setHeadSql = (trajectoryId: string, scope: string, sha: string): string =>
  `INSERT INTO sf_heads(trajectory_id, scope, commit_sha) VALUES (${lit(trajectoryId)}, ${lit(scope)}, ${lit(sha)})
   ON CONFLICT (trajectory_id, scope) DO UPDATE SET commit_sha = EXCLUDED.commit_sha, updated_at = now();`

/** Lock of a trajectory: a psql session holding an advisory lock for as long as this process lives
 *  (it ends when its stdin closes, hence also when this process is killed). */
export function lockTrajectory(db: string, trajectoryId: string): Promise<ChildProcess> {
  return new Promise((resolve, reject) => {
    const child = spawn('psql', ['-tAqX', '-d', dsn(db)], { stdio: ['pipe', 'pipe', 'pipe'] })
    let out = ''
    child.stdout.on('data', (c: Buffer) => {
      out += c.toString('utf8')
      if (out.includes('t')) resolve(child)
      else if (out.includes('f')) {
        child.stdin.end()
        reject(new Error(`trajectory ${trajectoryId}: already conducted by another process (lock held)`))
      }
    })
    child.on('error', reject)
    child.on('exit', (code) => reject(new Error(`trajectory ${trajectoryId}: lock session ended (psql exit ${String(code)})`)))
    child.stdin.write(`SELECT pg_try_advisory_lock(hashtext(${lit(`sf_traj|${trajectoryId}`)}));\n`)
  })
}
