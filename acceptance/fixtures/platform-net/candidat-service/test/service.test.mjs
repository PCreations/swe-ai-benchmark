// Suite DU CANDIDAT du faux service de acceptance/T93.spec.ts, lancee par
// `npm test` (node --test), donc par le hook de T91 dans le bras a hook.
// Elle consigne les trois variables qu'elle recoit et ecrit une ligne dans la
// base de DATABASE_URL : la suite de T93 verifie qu'elle a tourne avec la base
// et les topics de SA trajectoire (ADR-027 decision 4).
import { test } from 'node:test';
import * as assert from 'node:assert/strict';
import { appendFileSync, mkdirSync, readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { join } from 'node:path';

const cfg = JSON.parse(readFileSync(new URL('../t93-config.json', import.meta.url), 'utf8'));

test('la suite du candidat ecrit dans la base de sa trajectoire', () => {
  mkdirSync(cfg.marques, { recursive: true });
  appendFileSync(
    join(cfg.marques, 'tests-env.jsonl'),
    `${JSON.stringify({ at: Date.now(), pid: process.pid, PORT: process.env.PORT ?? null, DATABASE_URL: process.env.DATABASE_URL ?? null, KAFKA_BROKERS: process.env.KAFKA_BROKERS ?? null })}\n`,
  );
  const url = process.env.DATABASE_URL ?? '';
  assert.notEqual(url, '', 'DATABASE_URL absente');
  const r = spawnSync('psql', ['-w', '-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', url, '-c', "CREATE TABLE IF NOT EXISTS t93_depuis_les_tests (valeur text NOT NULL); INSERT INTO t93_depuis_les_tests VALUES ('suite-du-candidat')"], { encoding: 'utf8' });
  assert.equal(r.status, 0, `psql : ${String(r.stderr)}`);
});
