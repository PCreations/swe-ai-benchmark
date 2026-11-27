// Removes what dry runs leave behind for the given manifest ids: the trajectory services (database, role, topics,
// registry row) whose trajectory id starts with "<id>|", and the experiment database named on the command line.
//   node dry-run/cleanup.mjs <manifest-id>=<database> [...]
// It touches nothing else (in particular no `bench_traj_*` of another id, no database of another work package).
import { execFileSync } from 'node:child_process'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'
const HERE = path.dirname(fileURLToPath(import.meta.url))
const { provisionTrajectoryService, releaseTrajectoryService } = await import(path.join(HERE, '..', 'dist', 'bricks.js'))
const psql = (sql) => execFileSync('psql', ['-tAqX', '-d', 'postgres', '-c', sql], { encoding: 'utf8' }).trim()
for (const arg of process.argv.slice(2)) {
  const [id, database] = arg.split('=')
  const ids = psql(`SELECT trajectory_id FROM bench_trajectory_services WHERE trajectory_id LIKE '${id.replace(/'/g, "''")}|%' ORDER BY 1`).split('\n').filter((x) => x !== '')
  for (const t of ids) {
    await releaseTrajectoryService(await provisionTrajectoryService({ trajectoryId: t }))
    console.log(`released ${t}`)
  }
  if (database !== undefined && /^sf_[a-z0-9_]+$/.test(database)) {
    psql(`DROP DATABASE IF EXISTS "${database}" WITH (FORCE)`)
    console.log(`dropped database ${database}`)
  }
}
