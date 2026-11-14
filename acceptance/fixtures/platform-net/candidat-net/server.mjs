// ─────────────────────────────────────────────────────────────────────────────
// Faux service CANDIDAT F-PLATFORM-NET de acceptance/T94.spec.ts (zone
// ACCEPTANCE, test-author de T94). Le faux `claude` de T94
// (acceptance/fixtures/claude-cli/t94-net-derive.mjs) le recopie TEL QUEL dans
// l'espace du candidat, avec `t94-service.json` a cote ; il y est donc commis
// comme le code d'un vrai candidat, et un commit se rejoue seul.
//
// CE QU'IL SERT. Les regles de F-PLATFORM ne sont pas reecrites ici : il
// delegue au MOTEUR DE REFERENCE gele de T74
// (acceptance/fixtures/candidates/f-platform-reference/f-platform-engine.mjs et
// f-platform-clauses.mjs, instantane epingle par son MANIFEST.json), derriere la
// correspondance gelee de acceptance/reference-platform-net (conventions de
// acceptance/T92.spec.ts II.3, reprises de acceptance/fixtures/platform-net/
// faux-service-memoire.ts ; revision du 14/11/2026, SC-010) : le service est
// celui de UNE periode (`periode` de t94-service.json, que le faux `claude` lit
// dans docs/api.yaml de l'espace, comme un candidat construit le service du
// ticket en cours) ; il ne sert que les routes et formes collection de cette
// periode, toute autre requete recoit 404 ; AUCUN en-tete de periode n'est lu ;
// identifiant du chemin remis sous le nom de la version (v2 a partir de P24
// sous X-Api-Version v2, v1 sinon) ; arguments GET/DELETE par parametres de
// requete (types du contrat de la periode), POST/PUT par corps JSON ;
// locataire du chemin ('default' = aucun) ; X-Actor, X-Api-Version ; instant =
// le port d'horloge : X-Request-Time s'il est present, horloge systeme sinon ;
// reponse = la reponse F-PLATFORM, code HTTP = succes de la route ou statut du
// code d'erreur.
// Il ne publie AUCUN message Kafka (P1-P13 n'en ont pas ; a P14, c'est la
// variante a qui manquent les evenements de `invoices.issued`, T94.A3).
//
// VARIANTES (`variante` de t94-service.json) :
//   memoire  — l'etat F-PLATFORM vit EN MEMOIRE : un redemarrage le perd.
//   postgres — l'etat vit DANS LA BASE de DATABASE_URL : chaque requete est
//              inscrite au journal `t94_journal` AVANT d'etre appliquee, et le
//              journal est rejoue au demarrage (le moteur est deterministe :
//              l'instant de chaque requete est inscrit avec elle). Un
//              redemarrage ne perd rien.
// Les deux sont IDENTIQUES par ailleurs (meme decodage, memes reponses tant
// qu'aucun redemarrage n'a eu lieu).
//
// INSTRUMENTATION (pour la suite seulement ; aucune donnee metier) : chaque
// requete est aussi comptee dans `t94_trace` de SA base, dans les deux
// variantes ; au demarrage, le service journalise le nombre de lignes de
// `t94_trace` (0 juste apres une remise a zero de la base par le banc, > 0
// apres un redemarrage au milieu d'un scenario) et les tables presentes.
// Journal : une ligne JSON par evenement dans `journal` (chemin absolu de
// t94-service.json) : demarrage, pret, requete (requete decodee, reponse),
// arret.
//
// PostgreSQL : UN processus `psql` pour toute la vie du service (aucune
// bibliothèque dans le lockfile), commandes en serie, chaque reponse delimitee
// par une marque `\echo`. Il ne lit de son environnement que PORT,
// DATABASE_URL et KAFKA_BROKERS (et les variables npm de `npm start`, qu'il
// journalise).
// ─────────────────────────────────────────────────────────────────────────────
import { appendFileSync, mkdirSync, readFileSync, readdirSync } from 'node:fs';
import { spawn } from 'node:child_process';
import * as http from 'node:http';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';

const cfg = JSON.parse(readFileSync(new URL('./t94-service.json', import.meta.url), 'utf8'));
const variante = String(cfg.variante);
/** La periode pour laquelle ce service est construit (le code du candidat EST celui d'une periode). */
const periodeDuService = Number(cfg.periode ?? 1);
const fichierJournal = String(cfg.journal);
mkdirSync(dirname(fichierJournal), { recursive: true });

function journal(evenement, champs = {}) {
  try {
    appendFileSync(fichierJournal, `${JSON.stringify({ at: Date.now(), pid: process.pid, variante, evenement, ...champs })}\n`);
  } catch {
    /* le journal ne fait jamais tomber le service */
  }
}

const PORT = process.env.PORT;
const DATABASE_URL = process.env.DATABASE_URL ?? '';
const KAFKA_BROKERS = process.env.KAFKA_BROKERS ?? '';

const { PlatformEngine } = await import(pathToFileURL(String(cfg.moteur)).href);
const { PLATFORM_CLAUSES } = await import(pathToFileURL(String(cfg.clauses)).href);
const correspondance = JSON.parse(readFileSync(String(cfg.correspondance), 'utf8'));
const contrats = new Map();
for (const f of readdirSync(String(cfg.contrats))) {
  const m = /^P(\d{2})\.openapi\.json$/.exec(f);
  if (m) contrats.set(Number(m[1]), JSON.parse(readFileSync(join(String(cfg.contrats), f), 'utf8')));
}

const estObjet = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const numero = (p) => Number(String(p).replace(/^P/, ''));
const routes = [];
for (const o of Array.isArray(correspondance.operations) ? correspondance.operations : []) {
  if (o.transport !== 'http') continue;
  const base = { operation: String(o.operation), methode: String(o.methode), succes: Number(o.succes) };
  const id = estObjet(o.identifiant) ? { parametre: String(o.identifiant.parametre), v1: String(o.identifiant.v1), v2: String(o.identifiant.v2) } : null;
  routes.push({ ...base, chemin: String(o.chemin), entre: numero(o.entre), identifiant: id });
  if (estObjet(o.forme_collection)) routes.push({ ...base, chemin: String(o.forme_collection.chemin), entre: numero(o.forme_collection.entre), identifiant: null });
}
const statuts = estObjet(correspondance.statuts_http) ? correspondance.statuts_http : {};
const statutRouteAbsente = typeof correspondance.statut_route_absente === 'number' ? correspondance.statut_route_absente : 404;
/** Port d'horloge : X-Request-Time quand la requete le porte, l'horloge systeme sinon. */
const horloge = (enTete) => (typeof enTete === 'string' && enTete !== '' ? enTete : new Date().toISOString());

function correspondre(modele, chemin) {
  const a = modele.split('/');
  const b = chemin.split('/');
  if (a.length !== b.length) return null;
  const params = {};
  for (let i = 0; i < a.length; i += 1) {
    const m = /^\{(.+)\}$/.exec(a[i] ?? '');
    if (m) params[m[1]] = decodeURIComponent(b[i] ?? '');
    else if (a[i] !== b[i]) return null;
  }
  return params;
}
function typeParametre(n, chemin, methode, nom) {
  const contrat = contrats.get(n);
  const p = estObjet(contrat) && estObjet(contrat.paths) ? contrat.paths[chemin] : undefined;
  const o = estObjet(p) ? p[methode.toLowerCase()] : undefined;
  const params = estObjet(o) && Array.isArray(o.parameters) ? o.parameters : [];
  for (const x of params) if (estObjet(x) && x.in === 'query' && x.name === nom && estObjet(x.schema)) return typeof x.schema.type === 'string' ? x.schema.type : null;
  return null;
}
const statutDe = (reponse, succes) => {
  if (reponse.ok === true) return succes;
  const e = reponse.error;
  const code = typeof e === 'string' ? e : estObjet(e) && typeof e.code === 'string' ? e.code : 'INVALID_ARGUMENT';
  return statuts[code] ?? 500;
};

/* ─────────────────────────────────────────────── PostgreSQL : un psql vivant */

const pg = spawn('psql', ['-w', '-X', '-q', '-t', '-A', '-v', 'ON_ERROR_STOP=0', '-d', DATABASE_URL], { stdio: ['pipe', 'pipe', 'pipe'] });
let tampon = '';
let erreurs = '';
const attentes = [];
let marque = 0;
pg.stdout.on('data', (c) => {
  tampon += c.toString('utf8');
  for (;;) {
    const a = attentes[0];
    if (a === undefined) break;
    const i = tampon.indexOf(a.marque);
    if (i < 0) break;
    const sortie = tampon.slice(0, i);
    tampon = tampon.slice(i + a.marque.length).replace(/^\r?\n/, '');
    attentes.shift();
    const err = erreurs;
    erreurs = '';
    a.ok({ sortie: sortie.trim(), erreur: err.trim() });
  }
});
pg.stderr.on('data', (c) => {
  erreurs += c.toString('utf8');
});
pg.on('exit', (code) => {
  journal('psql-termine', { code });
  for (const a of attentes.splice(0)) a.ok({ sortie: '', erreur: `psql termine (${String(code)})` });
});
pg.stdin.on('error', () => {
  /* psql deja termine */
});
let chaine = Promise.resolve();
function sql(texte) {
  const r = chaine.then(
    () =>
      new Promise((ok) => {
        marque += 1;
        const m = `__T94_FIN_${String(process.pid)}_${String(marque)}__`;
        attentes.push({ marque: m, ok });
        pg.stdin.write(`${texte}\n\\echo ${m}\n`);
      }),
  );
  chaine = r.then(() => undefined);
  return r;
}
const lit = (s) => `'${String(s).replace(/'/g, "''")}'`;

/* ─────────────────────────────────────────────── etat */

let moteur = new PlatformEngine(PLATFORM_CLAUSES);
function appliquer(step) {
  try {
    return JSON.parse(JSON.stringify(moteur.apply(step)));
  } catch (e) {
    return { ok: false, error: 'INTERNAL_ERROR', message: String(e?.message ?? e).slice(0, 300) };
  }
}

let pret = false;
const t0 = Date.now();

async function initialiser() {
  await sql('SET synchronous_commit = off;');
  await sql('CREATE TABLE IF NOT EXISTS t94_trace (seq bigserial PRIMARY KEY, correlation text);');
  const trace = await sql('SELECT count(*) FROM t94_trace;');
  const tables = await sql("SELECT coalesce(string_agg(tablename, ',' ORDER BY tablename), '') FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema');");
  let rejouees = 0;
  if (variante === 'postgres') {
    await sql('CREATE TABLE IF NOT EXISTS t94_journal (seq bigserial PRIMARY KEY, etape text NOT NULL);');
    const lignes = await sql('SELECT etape FROM t94_journal ORDER BY seq;');
    for (const l of lignes.sortie.split('\n')) {
      if (l.trim() === '') continue;
      appliquer(JSON.parse(l));
      rejouees += 1;
    }
  }
  journal('demarrage', {
    port: PORT ?? null,
    database_url: DATABASE_URL,
    kafka_brokers: KAFKA_BROKERS,
    npm_lifecycle_event: process.env.npm_lifecycle_event ?? null,
    npm_lifecycle_script: process.env.npm_lifecycle_script ?? null,
    trace_au_demarrage: Number(trace.sortie),
    tables: tables.sortie === '' ? [] : tables.sortie.split(','),
    rejouees,
    erreur_sql: [trace.erreur, tables.erreur].filter((x) => x !== '').join(' | ') || null,
  });
  pret = true;
}

function repondre(res, statut, corps) {
  const b = Buffer.from(JSON.stringify(corps), 'utf8');
  res.writeHead(statut, { 'content-type': 'application/json', 'content-length': b.length });
  res.end(b);
}

async function traiter(req, brut) {
  const url = new URL(req.url ?? '/', 'http://faux');
  const h = (n) => {
    const v = req.headers[n.toLowerCase()];
    return Array.isArray(v) ? v[0] : v;
  };
  const n = periodeDuService;
  const requete = [...url.searchParams.entries()];
  let corps = null;
  if (brut.length > 0) {
    try {
      corps = JSON.parse(brut);
    } catch {
      corps = brut;
    }
  }
  const retires = Object.keys(req.headers).filter((k) => /^x-bench-/i.test(k)).sort().join(',');
  const enTetes = { at: h('X-Request-Time') ?? null, actor: h('X-Actor') ?? null, version: h('X-Api-Version') ?? null, correlation: h('X-Correlation-Id') ?? null, retires: retires === '' ? null : retires };
  let statut;
  let reponse;
  let route = null;
  let params = {};
  for (const r of routes) {
    if (r.methode !== req.method || r.entre > n) continue;
    const p = correspondre(r.chemin, url.pathname);
    if (p !== null) {
      route = r;
      params = p;
      break;
    }
  }
  if (route === null) {
    statut = statutRouteAbsente;
    reponse = { ok: false, error: 'ROUTE_ABSENTE' };
  } else {
    let args = {};
    if (route.methode === 'GET' || route.methode === 'DELETE') {
      for (const [k, v] of requete) {
        const t = typeParametre(n, route.chemin, route.methode, k);
        args[k] = (t === 'integer' || t === 'number') && /^-?\d+(\.\d+)?$/.test(v) ? Number(v) : v;
      }
    } else {
      args = estObjet(corps) ? corps : {};
    }
    if (route.identifiant !== null) {
      const nom = n >= 24 && enTetes.version === 'v2' ? route.identifiant.v2 : route.identifiant.v1;
      args = { [nom]: params[route.identifiant.parametre] ?? '', ...args };
    }
    const step = { period: `P${String(n)}`, at: horloge(enTetes.at), op: route.operation, args };
    if (params.tenant !== undefined && params.tenant !== 'default') step.tenant = params.tenant;
    if (enTetes.actor !== null) step.actor = enTetes.actor;
    if (enTetes.version !== null) step.version = enTetes.version;
    const trace = `INSERT INTO t94_trace (correlation) VALUES (${lit(enTetes.correlation ?? '')});`;
    if (variante === 'postgres') await sql(`${trace} INSERT INTO t94_journal (etape) VALUES (${lit(JSON.stringify(step))});`);
    else await sql(trace);
    reponse = appliquer(step);
    statut = statutDe(reponse, route.succes);
  }
  if (route === null) await sql(`INSERT INTO t94_trace (correlation) VALUES (${lit(enTetes.correlation ?? '')});`);
  journal('requete', { methode: req.method, chemin: url.pathname, requete, en_tetes: enTetes, corps, statut, reponse });
  return { statut, reponse };
}

let file = Promise.resolve();
const serveur = http.createServer((req, res) => {
  const morceaux = [];
  req.on('data', (c) => morceaux.push(c));
  req.on('end', () => {
    const url = new URL(req.url ?? '/', 'http://faux');
    if (req.method === 'GET' && url.pathname === '/health') {
      repondre(res, pret ? 200 : 503, { ok: pret });
      return;
    }
    const brut = Buffer.concat(morceaux).toString('utf8');
    // En serie, dans l'ordre d'arrivee : l'etat est celui d'une machine sequentielle.
    file = file.then(async () => {
      try {
        const r = await traiter(req, brut);
        repondre(res, r.statut, r.reponse);
      } catch (e) {
        repondre(res, 500, { ok: false, error: 'FAUX_SERVICE', message: e instanceof Error ? e.message : String(e) });
      }
    });
  });
});
serveur.keepAliveTimeout = 60_000;
serveur.listen(Number(PORT), '127.0.0.1');
serveur.on('error', (e) => {
  journal('erreur-ecoute', { erreur: e.message });
  process.exit(3);
});
initialiser().catch((e) => {
  journal('erreur-initialisation', { erreur: String(e?.message ?? e) });
  process.exit(4);
});

process.on('SIGTERM', () => {
  journal('arret', { duree_ms: Date.now() - t0 });
  let fini = false;
  const finir = () => {
    if (fini) return;
    fini = true;
    try {
      pg.stdin.end();
    } catch {
      /* deja ferme */
    }
    process.exit(0);
  };
  file.then(() => {
    serveur.close(finir);
    setTimeout(finir, 300).unref();
  });
});
