// `backup`: PostgreSQL dump + git bundles of every repository, written to a backup directory that is itself a git
// repository on the data branch; `--push` commits it and pushes the branch to the configured remote.
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as path from 'node:path'

import type { Manifest } from './plan.js'
import { dsn, git, lit, log, rows, sha256 } from './util.js'

const PART_BYTES = 40 * 1024 * 1024

export function backupDir(m: Manifest): string {
  return m.backup.repo !== null ? path.resolve(m.backup.repo) : path.join(m.root, 'backup')
}

export function runBackup(db: string, m: Manifest, opts: { push: boolean; remote: string | null }): unknown {
  const dir = backupDir(m)
  fs.mkdirSync(dir, { recursive: true })
  if (!fs.existsSync(path.join(dir, '.git'))) {
    git(dir, ['init', '--quiet'])
    git(dir, ['checkout', '--quiet', '--orphan', m.backup.branch])
  }
  const sub = path.join(dir, m.id)
  fs.rmSync(sub, { recursive: true, force: true })
  fs.mkdirSync(path.join(sub, 'db'), { recursive: true })
  fs.mkdirSync(path.join(sub, 'repos'), { recursive: true })
  // Database dump, gzip, split in parts small enough for a git host.
  execFileSync('sh', ['-c', 'pg_dump --no-owner -d "$1" | gzip -n | split -b "$2" -d -a 4 - "$3"', 'sh', dsn(db), String(PART_BYTES), path.join(sub, 'db', `${db}.sql.gz.part-`)], { stdio: ['ignore', 'ignore', 'pipe'] })
  const trajectories = rows<{ trajectory_id: string; workspace_dir: string }>(db, `SELECT trajectory_id, workspace_dir FROM sf_trajectories WHERE manifest_id = ${lit(m.id)}`)
  const repos: { trajectory_id: string; bundle: string; head: string }[] = []
  for (const t of trajectories) {
    if (!fs.existsSync(path.join(t.workspace_dir, '.git'))) continue
    const name = `${sha256(t.trajectory_id).slice(0, 24)}.bundle`
    git(t.workspace_dir, ['bundle', 'create', '--quiet', path.join(sub, 'repos', name), '--all'])
    repos.push({ trajectory_id: t.trajectory_id, bundle: `repos/${name}`, head: git(t.workspace_dir, ['rev-parse', 'HEAD']) })
  }
  const parts = fs.readdirSync(path.join(sub, 'db')).sort()
  const index = {
    schema: 'no-net.backup/1',
    manifest_id: m.id,
    database: db,
    at: new Date().toISOString(),
    db_parts: parts.map((p) => ({ file: `db/${p}`, bytes: fs.statSync(path.join(sub, 'db', p)).size, sha256: sha256(fs.readFileSync(path.join(sub, 'db', p))) })),
    restore: `cat db/${db}.sql.gz.part-* | gunzip | psql -d <database>; git clone repos/<hash>.bundle`,
    repositories: repos,
  }
  fs.writeFileSync(path.join(sub, 'BACKUP.json'), `${JSON.stringify(index, null, 2)}\n`)
  let pushed: string | null = null
  let commit: string | null = null
  if (opts.push) {
    git(dir, ['add', '-A'])
    git(dir, ['commit', '--quiet', '--allow-empty', '-m', `no-net data backup ${m.id} ${index.at}`])
    commit = git(dir, ['rev-parse', 'HEAD'])
    const remote = opts.remote ?? m.backup.remote
    if (remote === null) throw new Error('backup --push: no remote (manifest `backup.remote` or --remote)')
    git(dir, ['push', '--quiet', remote, `HEAD:refs/heads/${m.backup.branch}`])
    pushed = `${remote} ${m.backup.branch}`
  }
  log(`backup written to ${sub} (${String(parts.length)} dump part(s), ${String(repos.length)} repository bundle(s))${pushed !== null ? `, pushed to ${pushed}` : ''}`)
  return { ...index, directory: sub, commit, pushed }
}
