// Tout l'etat de l'experience : tables `sf_*` d'une base PostgreSQL (celle du manifeste).
// Les tables du grand livre des jetons (`bench_token_ledger*`, brique NET) vivent dans la meme base.
import { execFileSync, spawn, type ChildProcess } from 'node:child_process'

import { ensureTokenLedgerTables } from './bricks.js'
import { dsn, jlit, lit, psql, rows } from './util.js'

export const SCHEMA = `
CREATE TABLE IF NOT EXISTS sf_manifests (
  manifest_id text PRIMARY KEY, sha256 text NOT NULL, manifest jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS sf_trajectories (
  trajectory_id text PRIMARY KEY, manifest_id text NOT NULL, arm text NOT NULL, repetition integer NOT NULL, pairing_key text NOT NULL,
  steps integer NOT NULL, status text NOT NULL DEFAULT 'en_cours', workspace_dir text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz);
-- Tete de chaque espace de travail : dernier commit persiste (reprise : l'espace y est ramene avant toute session).
CREATE TABLE IF NOT EXISTS sf_heads (
  trajectory_id text NOT NULL, scope text NOT NULL, commit_sha text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trajectory_id, scope));
-- La demande d'une etape telle qu'emise (jamais reecrite).
CREATE TABLE IF NOT EXISTS sf_tickets (
  trajectory_id text NOT NULL, step integer NOT NULL, scope text NOT NULL DEFAULT 'trajectoire', key text NOT NULL, step_type text NOT NULL,
  period integer NOT NULL, revision integer NOT NULL, entering integer NOT NULL, restored integer NOT NULL, leaving integer NOT NULL,
  routes_added integer NOT NULL, routes_removed integer NOT NULL, text text NOT NULL, sha256 text NOT NULL,
  emitted_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, scope));
-- Le decoupage d'une demande en tickets de livraison.
CREATE TABLE IF NOT EXISTS sf_backlogs (
  trajectory_id text NOT NULL, step integer NOT NULL, scope text NOT NULL DEFAULT 'trajectoire', tickets jsonb NOT NULL, raw text,
  valid boolean NOT NULL, fallback_reason text, foreign_changes jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, scope));
-- Une ligne par session d'agent persistee (jamais rejouee).
CREATE TABLE IF NOT EXISTS sf_sessions (
  trajectory_id text NOT NULL, step integer NOT NULL, scope text NOT NULL, kind text NOT NULL, turn integer NOT NULL,
  poste text NOT NULL, session_id text NOT NULL, status text NOT NULL, failure_reason text, model text NOT NULL, effort text,
  prompt text NOT NULL, commit_sha text, usage jsonb NOT NULL, price_usd double precision, price_basis text NOT NULL,
  ledger_status text, num_turns integer, duration_ms bigint NOT NULL, tracker_reads jsonb NOT NULL, ledger_campaign text NOT NULL,
  attempts integer NOT NULL DEFAULT 1, started_at timestamptz NOT NULL, finished_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trajectory_id, step, scope, kind, turn));
-- Un controle joue par le banc (recette, mesure, porte bloquante d'une sonde).
CREATE TABLE IF NOT EXISTS sf_controls (
  trajectory_id text NOT NULL, step integer NOT NULL, scope text NOT NULL, turn integer NOT NULL, commit_sha text NOT NULL,
  period integer NOT NULL, revision integer NOT NULL, seed text NOT NULL, build jsonb NOT NULL, http jsonb NOT NULL, routes jsonb NOT NULL,
  ui jsonb NOT NULL, ui_impl text NOT NULL, ui_scope text NOT NULL, red jsonb NOT NULL, report text, duration_ms bigint NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, scope, turn));
-- La mesure complete, non transmise : une ligne par clause en vigueur et par canal.
CREATE TABLE IF NOT EXISTS sf_measures (
  trajectory_id text NOT NULL, step integer NOT NULL, clause text NOT NULL, channel text NOT NULL, passed boolean NOT NULL, detail jsonb,
  PRIMARY KEY (trajectory_id, step, clause, channel));
-- Le tirage d'incident de chaque clause en echec a la mesure (une ligne par tirage, emis ou non).
CREATE TABLE IF NOT EXISTS sf_incidents (
  trajectory_id text NOT NULL, step integer NOT NULL, clause text NOT NULL, seed text NOT NULL, draw double precision NOT NULL,
  probability double precision NOT NULL, drawn boolean NOT NULL, emitted boolean NOT NULL, suppressed_reason text,
  channel text NOT NULL, rule_text text NOT NULL, symptom text NOT NULL, incident_id text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, clause));
-- Une session de QA exploratoire : ce qu'elle a recu et ce qu'elle a rendu.
CREATE TABLE IF NOT EXISTS sf_qa (
  trajectory_id text NOT NULL, step integer NOT NULL, explored_step integer NOT NULL, explored_commit text NOT NULL, service_url text NOT NULL,
  prompt text NOT NULL, inputs jsonb NOT NULL, report text NOT NULL, report_found boolean NOT NULL, session_status text NOT NULL,
  service_restarts integer NOT NULL DEFAULT 0, deploy jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (trajectory_id, step));
CREATE TABLE IF NOT EXISTS sf_snapshots (
  trajectory_id text NOT NULL, step integer NOT NULL, commit_sha text NOT NULL, archive_path text NOT NULL, sha256 text NOT NULL, bytes bigint NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step));
CREATE TABLE IF NOT EXISTS sf_probes (
  trajectory_id text NOT NULL, step integer NOT NULL, kind text NOT NULL, status text NOT NULL, from_commit text NOT NULL,
  corrections integer NOT NULL, price_usd double precision, initial_red jsonb NOT NULL, final_red jsonb NOT NULL, detail jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_id, step, kind));
-- Cloture d'une etape : rien de l'etape n'est rejoue apres cette ligne.
CREATE TABLE IF NOT EXISTS sf_steps (
  trajectory_id text NOT NULL, step integer NOT NULL, key text NOT NULL, step_type text NOT NULL, period integer NOT NULL, revision integer NOT NULL,
  final_commit text NOT NULL, tickets integer NOT NULL, corrections integer NOT NULL, recette_green boolean NOT NULL,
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
  // Creation concurrente par plusieurs processus : sous verrou consultatif.
  psql(db, `BEGIN; SELECT pg_advisory_xact_lock(hashtext('sf_schema')); ${SCHEMA} COMMIT;`)
  ensureTokenLedgerTables(db)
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

/** Verrou d'une trajectoire : une session psql qui tient un verrou consultatif tant que ce processus vit
 *  (elle se termine a la fermeture de son entree standard, donc aussi quand ce processus est tue). */
export function lockTrajectory(db: string, trajectoryId: string): Promise<ChildProcess> {
  return new Promise((resolve, reject) => {
    const child = spawn('psql', ['-tAqX', '-d', dsn(db)], { stdio: ['pipe', 'pipe', 'pipe'] })
    let out = ''
    child.stdout.on('data', (c: Buffer) => {
      out += c.toString('utf8')
      if (out.includes('t')) resolve(child)
      else if (out.includes('f')) {
        child.stdin.end()
        reject(new Error(`trajectoire ${trajectoryId} : deja conduite par un autre processus (verrou tenu)`))
      }
    })
    child.on('error', reject)
    child.stdin.write(`SELECT pg_try_advisory_lock(hashtext(${lit(`sf_traj|${trajectoryId}`)}));\n`)
  })
}
