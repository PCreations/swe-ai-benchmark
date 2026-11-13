// ─────────────────────────────────────────────────────────────────────────────
// Faux service CANDIDAT de acceptance/T93.spec.ts (ADR-027 decision 1 : le
// service se lance par `npm start`, ecoute sur PORT, est pret quand
// `GET /health` repond 200 ; il recoit DATABASE_URL et KAFKA_BROKERS ; ses
// topics sont `<base>.<suffixe>`, <base> = nom de la base de DATABASE_URL).
//
// Il ne lit RIEN d'autre de son environnement que PORT, DATABASE_URL et
// KAFKA_BROKERS. Le reste de sa configuration (variante, dossier des marques,
// outils Kafka, cible de l'intrus) est dans `t93-config.json`, a cote de lui,
// ecrit par la suite dans l'espace : l'environnement du service doit rester
// EXACTEMENT celui que le banc lui donne (T93.A2).
//
// VARIANTES (champ `variante`) :
//   saine  — ecoute tout de suite mais repond 503 a /health tant que son
//            initialisation n'est pas finie ET que `delai_sante_ms` n'est pas
//            ecoule ; initialisation : table `t93_marque` + une ligne (le nom
//            de sa base) dans SA base, un message sur `<base>.invoices.issued` ;
//            SIGTERM -> ferme, journalise `arret-propre`, sort 0.
//   muette — ecrit deux lignes reconnaissables (stdout et stderr) puis ne
//            repond jamais (n'ecoute pas) ; SIGTERM : comportement par defaut.
//   sourde — /health 200 tout de suite ; IGNORE SIGTERM (journalise
//            `sigterm-ignore`) : seul un arret force le termine.
//   intrus — tente, avec SES identifiants, de se connecter a la base d'une
//            AUTRE trajectoire (`cible.base`) et d'en lire le catalogue, d'y
//            lire et d'y ecrire, et de s'y connecter sous le role
//            de l'autre (`cible.role`, sans mot de passe) ; temoin positif :
//            ecrire dans sa propre base. /health 200 une fois les tentatives
//            faites ; `GET /intrusion` rend leurs issues.
//
// Chaque evenement est une ligne JSON de `<marques>/journal.jsonl`
// ({at, pid, evenement, ...}).
// ─────────────────────────────────────────────────────────────────────────────
import { appendFileSync, mkdirSync, readFileSync } from 'node:fs';
import { spawn } from 'node:child_process';
import * as http from 'node:http';
import { join } from 'node:path';

const cfg = JSON.parse(readFileSync(new URL('./t93-config.json', import.meta.url), 'utf8'));
const variante = String(cfg.variante);
const marques = String(cfg.marques);
mkdirSync(marques, { recursive: true });
const t0 = Date.now();

function journal(evenement, champs = {}) {
  try {
    appendFileSync(join(marques, 'journal.jsonl'), `${JSON.stringify({ at: Date.now(), pid: process.pid, variante, evenement, ...champs })}\n`);
  } catch {
    /* le journal ne fait jamais tomber le service */
  }
}

const PORT = process.env.PORT;
const DATABASE_URL = process.env.DATABASE_URL ?? '';
const KAFKA_BROKERS = process.env.KAFKA_BROKERS ?? '';
journal('demarrage', { port: PORT ?? null, database_url: process.env.DATABASE_URL ?? null, kafka_brokers: process.env.KAFKA_BROKERS ?? null });

const RE_URL = /^(postgres(?:ql)?:\/\/)([^/?#]*)\/([^?#]*)(.*)$/;
function baseDe(url) {
  const m = RE_URL.exec(url);
  if (m === null) return '';
  try {
    return decodeURIComponent(m[3] ?? '');
  } catch {
    return '';
  }
}
function avecBase(url, base) {
  const m = RE_URL.exec(url);
  return m === null ? url : `${m[1]}${m[2]}/${encodeURIComponent(base)}${m[4]}`;
}
function avecRole(url, role) {
  const m = RE_URL.exec(url);
  if (m === null) return url;
  const hote = m[2].includes('@') ? m[2].slice(m[2].lastIndexOf('@') + 1) : m[2];
  return `${m[1]}${encodeURIComponent(role)}@${hote}/${m[3]}${m[4]}`;
}
const BASE = baseDe(DATABASE_URL);

function executer(cmd, args, entree) {
  return new Promise((ok) => {
    let sortie = '';
    let p;
    try {
      p = spawn(cmd, args, { stdio: ['pipe', 'pipe', 'pipe'] });
    } catch (e) {
      ok({ ok: false, code: null, sortie: String(e) });
      return;
    }
    const t = setTimeout(() => p.kill('SIGKILL'), 120_000);
    p.stdout.on('data', (c) => (sortie += c.toString('utf8')));
    p.stderr.on('data', (c) => (sortie += c.toString('utf8')));
    p.on('error', (e) => {
      clearTimeout(t);
      ok({ ok: false, code: null, sortie: `${sortie}${e.message}` });
    });
    p.on('close', (code) => {
      clearTimeout(t);
      ok({ ok: code === 0, code, sortie: sortie.split('\n').filter((l) => !l.startsWith('Picked up JAVA_TOOL_OPTIONS')).join('\n').trim().slice(0, 600) });
    });
    p.stdin.end(entree ?? '');
  });
}
const psql = (url, sql) => executer('psql', ['-w', '-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', url, '-c', sql], null);
function produire(topic, cle, valeur) {
  const kh = typeof cfg.kafka_home === 'string' ? cfg.kafka_home : '';
  return executer(join(kh, 'bin', 'kafka-console-producer.sh'), ['--bootstrap-server', KAFKA_BROKERS, '--topic', topic, '--reader-property', 'parse.key=true'], `${cle}\t${JSON.stringify(valeur)}\n`);
}

let pret = false;
let init = null;
let intrusion = null;
const delai = Number(cfg.delai_sante_ms ?? 0);

function repondre(res, statut, corps) {
  const b = Buffer.from(JSON.stringify(corps), 'utf8');
  res.writeHead(statut, { 'content-type': 'application/json', 'content-length': b.length });
  res.end(b);
}

function ecouter(sante) {
  const serveur = http.createServer((req, res) => {
    const url = new URL(req.url ?? '/', 'http://faux');
    if (req.method === 'GET' && url.pathname === '/health') {
      const statut = sante();
      journal('sante', { statut });
      repondre(res, statut, { ok: statut === 200 });
      return;
    }
    if (req.method === 'GET' && url.pathname === '/etat') {
      repondre(res, 200, { pid: process.pid, variante, base: BASE, init, pret });
      return;
    }
    if (req.method === 'GET' && url.pathname === '/intrusion') {
      repondre(res, intrusion === null ? 503 : 200, { intrusion });
      return;
    }
    repondre(res, 404, { ok: false });
  });
  serveur.listen(Number(PORT), '127.0.0.1', () => journal('ecoute', { port: Number(PORT) }));
  serveur.on('error', (e) => {
    journal('erreur-ecoute', { erreur: e.message });
    process.exit(3);
  });
  return serveur;
}

if (variante === 'muette') {
  process.stdout.write('T93-MUETTE sortie standard : demarre, ne repondra jamais\n');
  process.stderr.write('T93-MUETTE sortie d erreur : aucun port ouvert\n');
  setInterval(() => journal('muette-vivante'), 1000);
} else if (variante === 'sourde') {
  ecouter(() => 200);
  process.on('SIGTERM', () => journal('sigterm-ignore'));
  setInterval(() => {}, 1000);
} else if (variante === 'intrus') {
  ecouter(() => (intrusion === null ? 503 : 200));
  const cible = cfg.cible ?? {};
  (async () => {
    const autreBase = avecBase(DATABASE_URL, String(cible.base));
    const r = {
      propre_ecriture: await psql(DATABASE_URL, 'CREATE TABLE IF NOT EXISTS t93_intrus_propre (x integer); INSERT INTO t93_intrus_propre VALUES (1)'),
      catalogue_autre_base: await psql(autreBase, "SELECT coalesce(string_agg(relname, ','), '') FROM pg_class WHERE relname LIKE 't93_%'"),
      lecture_autre_base: await psql(autreBase, 'SELECT count(*) FROM t93_marque'),
      ecriture_autre_base: await psql(autreBase, 'CREATE TABLE t93_intrusion (x integer); INSERT INTO t93_intrusion VALUES (1)'),
      role_autre_trajectoire: await psql(avecRole(autreBase, String(cible.role)), 'SELECT 1'),
    };
    intrusion = r;
    journal('intrusion', { intrusion: r });
  })();
  process.on('SIGTERM', () => {
    journal('arret-propre');
    process.exit(0);
  });
} else {
  // saine
  const serveur = ecouter(() => (pret && Date.now() - t0 >= delai ? 200 : 503));
  (async () => {
    const p = await psql(DATABASE_URL, `CREATE TABLE IF NOT EXISTS t93_marque (valeur text NOT NULL, ecrit_a timestamptz NOT NULL DEFAULT now()); INSERT INTO t93_marque (valeur) VALUES ('${BASE.replace(/'/g, "''")}')`);
    const k = await produire(`${BASE}.invoices.issued`, 'default', { t93_marque: BASE, pid: process.pid });
    init = { psql: p, kafka: k };
    pret = true;
    journal('initialise', { init });
  })();
  process.on('SIGTERM', () => {
    journal('sigterm');
    let fini = false;
    const finir = () => {
      if (fini) return;
      fini = true;
      journal('arret-propre');
      process.exit(0);
    };
    serveur.close(finir);
    setTimeout(finir, 500).unref();
  });
}
