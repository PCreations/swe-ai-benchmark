// test/service.test.mjs — suite DU CANDIDAT du faux service F-PLATFORM-NET
// (acceptance/T94.spec.ts), recopiee telle quelle par le faux `claude`.
// Elle ecrit dans SA base (DATABASE_URL de son environnement : celui du hook,
// ou `.env` par `node --env-file`), comme ADR-027 le tranche (« les tests du
// candidat ecrivent dans sa propre base, remise a zero par la porte »), et
// journalise ce qu'elle a recu dans le journal de `t94-service.json`.
import test from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';

const cfg = JSON.parse(readFileSync(new URL('../t94-service.json', import.meta.url), 'utf8'));

test('la suite du candidat ecrit dans sa propre base', () => {
  const url = process.env.DATABASE_URL ?? '';
  let ecrit = false;
  let erreur = null;
  try {
    execFileSync('psql', ['-w', '-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', url, '-c', 'CREATE TABLE IF NOT EXISTS t94_tests_candidat (x integer); INSERT INTO t94_tests_candidat VALUES (1)'], { stdio: ['ignore', 'pipe', 'pipe'] });
    ecrit = true;
  } catch (e) {
    erreur = String(e && e.message ? e.message : e).slice(0, 400);
  }
  appendFileSync(
    String(cfg.journal),
    `${JSON.stringify({ at: Date.now(), pid: process.pid, variante: String(cfg.variante), evenement: 'tests-du-candidat', database_url: url, port: process.env.PORT ?? null, kafka_brokers: process.env.KAFKA_BROKERS ?? null, ecrit, erreur })}\n`,
  );
  assert.equal(ecrit, true);
});
