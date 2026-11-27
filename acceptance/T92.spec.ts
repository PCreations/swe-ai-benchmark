/**
 * acceptance/T92.spec.ts — suite d'acceptation de la tache T92.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T92.A1 behaviour — chaque operation active de P1 a P24 a exactement une
 *                      route et chaque route une operation, et une source ou
 *                      ce n'est pas le cas est refusee en nommant l'operation
 *                      ou la route
 *   T92.A2 behaviour — le modele attendu servi en HTTP, avec PostgreSQL et
 *                      Kafka, rejoue la trajectoire principale de P1 a P24 et
 *                      reproduit chaque fait gele de F-PLATFORM, traduit par
 *                      la correspondance, y compris les messages attendus sur
 *                      chaque topic
 *   T92.A3 behaviour — a chaque periode, le contrat OpenAPI ecrit dans
 *                      `docs/api.yaml` est valide et ne decrit que les routes
 *                      actives a cette periode
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T92 est une tache d'extension ; son `spec_source` epingle ADR-027 L212-218.
 * Le contrat derive :
 *   - d'ADR-027 decision 1 : memes 24 tickets que F-PLATFORM, memes regles ;
 *     API REST (chaque operation devient une ressource et un verbe, codes HTTP
 *     declares, contrat OpenAPI dans `docs/api.yaml` reecrit a chaque periode,
 *     correspondance operation <-> route declaree une fois et verifiee) ;
 *     PostgreSQL obligatoire, schema libre, `DATABASE_URL` ; Kafka 4.3.2 KRaft,
 *     `KAFKA_BROKERS` ; P20 recu sur un topic, P14 et P18 publient ; service
 *     lance avec `PORT`, pret quand `GET /health` repond 200 ;
 *   - d'ADR-027 decision 2 : controles en boite noire, par HTTP et par les
 *     topics, jamais en lisant la base ; redemarrages imposes ;
 *   - de la RACINE GELEE `acceptance/reference-platform-net/`, ecrite par le
 *     fixture-transcriber de T92 AVANT cette suite, par le generateur
 *     acceptance/fixtures/platform-net/generer-reference.mjs, a partir des
 *     seules racines gelees de F-PLATFORM (acceptance/reference-platform :
 *     776 etapes, 543 faits) ;
 *   - des suites prouvees dont elle reprend le socle : T72 (chargement des
 *     paquets depuis leurs sources, roles a alias, comparaison partielle des
 *     faits `correspond`), T73 (documents de periode : rendu pur et ecriture
 *     dans l'espace du candidat), T83 (racine gelee + MANIFEST, commande du
 *     banc observee comme un processus apres `pnpm build`), T90 (PostgreSQL
 *     reel par socket, bases jetables).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T92 n'existait a
 * l'ecriture. Le seul code de paquet que la suite execute est le modele
 * F-PLATFORM existant (`createPlatformModel`, T70-T72), dans le FAUX service du
 * temoin de harnais de A2 ; aucune valeur attendue n'en vient.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI POUR L'IMPLEMENTEUR
 *
 * 0. REVISION DU 14/11/2026 (decision du mandant, ADR-027 Historique, SC-010).
 *    La reference est revisee avant toute campagne :
 *      - IDENTIFIANTS DANS LE CHEMIN, en REST idiomatique
 *        (`GET /tenants/{tenant}/bookings/{booking_id}`,
 *        `POST /tenants/{tenant}/bookings/{booking_id}/cancellation`,
 *        `DELETE /tenants/{tenant}/members/{member_id}`…) ; les autres
 *        arguments restent dans le corps (POST, PUT) ou la requete (GET,
 *        DELETE) ; la bijection operation <-> route est conservee ; les
 *        conventions de nommage sont ecrites et justifiees dans
 *        correspondance.json (conventions.chemins) ;
 *      - SANS IDENTIFIANT NATUREL (a partir de P24, identifiant renomme entre
 *        v1 et v2 et absent sous le nom de la version de la requete) : la
 *        FORME COLLECTION de la route, segment `/{id}` retire, tous les
 *        arguments tels quels (P24-12 :
 *        `GET /tenants/t-alpha/reservations?booking_id=v1r`, 400) ; c'est la
 *        meme route, identifiant omis, pas une seconde route ;
 *      - HORLOGE SEULE : `X-Bench-Period` disparait partout (flux, contrats,
 *        docs) ; `X-Bench-At` devient `X-Request-Time` ; un service est
 *        DEPLOYE pour une periode et ne sert que les routes du contrat de
 *        cette periode ; une requete vers une route absente recoit 404, sans
 *        effet, corps libre (P23-32 create_reservation, P23-33 frobnicate) ;
 *        les en-tetes X-Actor, X-Api-Version, X-Correlation-Id restent.
 *    CE QUE LA DOCUMENTATION REMISE AU CANDIDAT DOIT DIRE (docs/service.md et
 *    section « Transport » rendus par renderPlatformNetPeriodDocs, zone IMPL,
 *    texte libre) : le service lit l'instant courant par un PORT D'HORLOGE
 *    (interface Clock) branche dans sa RACINE DE COMPOSITION ; l'adaptateur
 *    par defaut est l'horloge systeme ; quand une requete porte
 *    `X-Request-Time`, l'adaptateur rend cet instant pour toute la requete (et
 *    `at` pour une commande sur topic) ; aucune periode n'est lue dans une
 *    requete ; une route qui n'est pas dans docs/api.yaml repond 404. Les
 *    contrats geles le disent deja (info.description, parametre Instant) ; la
 *    suite n'asserte pas ce texte libre, seulement l'egalite de docs/api.yaml
 *    au contrat gele (A3) et le comportement du modele servi (A2).
 *
 * 1. LA RACINE GELEE (lue, jamais ecrite) `acceptance/reference-platform-net/` :
 *      MANIFEST.json            empreinte de chaque fichier, sources, comptes ;
 *      correspondance.json      `bench.platform-net.correspondance/2` :
 *                               operations[] = { operation, entre ('Pn'),
 *                               route ('VERBE /chemin' | 'TOPIC <suffixe>'),
 *                               transport ('http' | 'topic'), methode, chemin,
 *                               succes, identifiant ({ parametre, v1, v2 } |
 *                               null), forme_collection ({ route, chemin,
 *                               entre } | null) | topic_commande,
 *                               topic_resultat, evenement } ; statuts_http ;
 *                               statut_route_absente (404) ; conventions
 *                               (periode, horloge, en-tetes, chemins,
 *                               identifiant de chemin, sans identifiant
 *                               naturel, arguments, prefixe des topics, route
 *                               absente, messages) ;
 *      topics.json              les 6 topics, sens, forme, periode d'entree ;
 *      contracts/Pnn.openapi.json  le contrat OpenAPI 3.1 de la periode n ;
 *      flows/Pnn.json           les etapes de la periode n traduites (requete
 *                               HTTP ou commande sur topic, `forme` element |
 *                               collection | simple | inconnue), la reponse
 *                               attendue (fait gele ; { statut: 404, corps:
 *                               null } sur une route absente, corps libre) et
 *                               les messages attendus.
 *
 * 2. LE CHARGEUR DE SOURCE (A1) — role `platformNetSource`, exporte par
 *    `@bench/scenario` ou `@bench/activities` (charges depuis leurs sources).
 *    Alias, premier exporte gagne : loadPlatformNetSource,
 *    loadPlatformNetReference, validatePlatformNetSource,
 *    checkPlatformNetSource, readPlatformNetSource,
 *    loadPlatformNetCorrespondence. Appel : `f(dossier)`, dossier absolu qui
 *    contient AU MOINS `correspondance.json` au format de la racine (les autres
 *    fichiers peuvent manquer) ; resultat eventuellement asynchrone.
 *    ACCEPTE : retour sans exception, et pas un objet `ok: false`. REFUSE :
 *    exception, ou objet `ok: false` ; le texte du refus (message de
 *    l'exception et ses champs propres, ou le JSON de l'objet) NOMME
 *    l'operation (nom entier) ou la route (identifiant 'VERBE /chemin' ou
 *    'TOPIC <suffixe>', tel quel). La verification se fait PERIODE PAR PERIODE
 *    (P1..P24) contre les operations F-PLATFORM (racines gelees
 *    acceptance/reference-platform, ou la source de clauses), pas contre la
 *    seule liste de la source : une operation retiree de la source est une
 *    operation sans route ; une route qui entre avant son operation est, a ces
 *    periodes, une route sans operation. REVISION : la forme collection d'une
 *    operation (`forme_collection.route`) est sa route identifiant omis, et
 *    compte avec les routes pour l'unicite : partagee avec la forme d'une
 *    autre operation, ou egale a la route d'une autre operation, la source
 *    est refusee en nommant cet identifiant 'VERBE /chemin'.
 *
 * 3. LE MODELE ATTENDU SERVI (A2) — sous-commande du banc
 *      `bench platform-net serve --period Pn`        (n = 1..24, sans zero)
 *    le modele DEPLOYE pour la periode n (ses routes, ses regles) ; la suite le
 *    relance avec `--period P(n+1)` a la fin de la periode n ;
 *    lancee comme un PROCESSUS par l'entree compilee d'apps/cli (bin, main ou
 *    dist/index.js ; `pnpm build` une fois si aucune n'existe), cwd = racine du
 *    depot, avec, comme le futur service candidat (T93), exactement en plus de
 *    l'environnement herite :
 *      PORT           port d'ecoute HTTP (127.0.0.1) ;
 *      DATABASE_URL   postgresql://<utilisateur>@/<base>?host=<socket> :
 *                     base PostgreSQL 18 neuve et vide, propre au rejeu ;
 *      KAFKA_BROKERS  127.0.0.1:9092 (ou la valeur de l'environnement).
 *    Pret quand `GET /health` repond 200 (delai 120 s). Arrete par SIGTERM
 *    (SIGKILL apres 10 s). PREFIXE DES TOPICS : le nom complet d'un topic est
 *    `<base>.<suffixe>`, `<base>` = nom de la base de DATABASE_URL ; la suite
 *    cree les 6 topics (une partition) AVANT le demarrage ; le service n'en
 *    cree aucun. Le service :
 *      - traduit chaque requete selon `correspondance.json` (conventions) :
 *        en-tetes X-Request-Time (instant, lu par son port d'horloge ; absent :
 *        horloge systeme), X-Actor, X-Api-Version, X-Correlation-Id ; AUCUN
 *        en-tete de periode (un `X-Bench-Period` recu est ignore) ; locataire
 *        et identifiant dans le chemin (identifiant remis sous le nom de la
 *        version) ; forme collection a partir de P24 ; arguments GET/DELETE en
 *        parametres de requete, POST/PUT en corps JSON ; reponse = la reponse
 *        F-PLATFORM ; code HTTP = succes de la route ou statut du code
 *        d'erreur ; verbe et chemin hors du contrat de sa periode -> 404, sans
 *        effet ;
 *      - commandes sur topic : valeur { at, tenant, actor?, version?, args },
 *        sans periode ;
 *      - consomme les commandes de `imports.requested` et
 *        `reservation-imports.requested` (y compris celles publiees avant qu'il
 *        soit pret) et publie UNE reponse par commande sur le topic de
 *        resultat (cle = locataire, en-tete Kafka `correlation-id` de la
 *        commande) ; apres un redemarrage, une commande deja traitee n'est ni
 *        rejouee ni republiee ;
 *      - publie, avant de repondre, les evenements `invoices.issued` et
 *        `members.erased` (forme : topics.json), avec l'en-tete
 *        `correlation-id` = X-Correlation-Id de la requete ;
 *      - garde TOUT son etat dans la base de DATABASE_URL : la suite le
 *        redemarre a la fin de chaque periode et en cours de periode, et le
 *        relance une fois sur une base neuve (l'etat doit alors etre vide)
 *        puis sur la sienne (l'etat doit revenir).
 *    La suite n'ouvre jamais la base du service ; elle ne lit que HTTP et les
 *    topics (ADR-027 decision 2).
 *
 * 4. LES DOCUMENTS DE PERIODE (A3) — deux roles, exportes par
 *    `@bench/scenario` ou `@bench/activities` :
 *      `platformNetPeriodDocs` (alias renderPlatformNetPeriodDocs,
 *        buildPlatformNetPeriodDocs, generatePlatformNetPeriodDocs,
 *        platformNetPeriodDocs, renderPlatformNetDocs) : `f(n)`, n entier
 *        1..24, rend les fichiers que le moteur ecrit dans l'espace du
 *        candidat a la periode n, dont 'docs/api.yaml' : objet ou Map indexe
 *        par chemin relatif, ou tableau de { path | relPath, content } ;
 *      `writePlatformNetPeriodDocs` (alias materializePlatformNetPeriodDocs,
 *        writePlatformNetDocs, applyPlatformNetPeriodDocs) : `f(espace, n)`,
 *        ECRIT ces fichiers dans le dossier `espace` (l'espace du candidat),
 *        en remplacant ceux qu'il aurait modifies et sans toucher aux autres.
 *    `docs/api.yaml` est le contrat OpenAPI de la periode, ecrit en YAML 1.2
 *    sous sa FORME JSON (sous-ensemble strict de YAML 1.2) : la suite le lit
 *    par JSON.parse. Il est egal (JSON canonique) a
 *    contracts/Pnn.openapi.json de la racine gelee.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   Preconditions (communes, vertes a HEAD) : MANIFEST exact ; sources
 *     F-PLATFORM inchangees ; generateur reproductible octet pour octet ;
 *     correspondance bijective a chaque periode contre les operations
 *     F-PLATFORM ; chaque contrat valide (validateur de la suite) et egal aux
 *     routes actives et a leurs formes collection actives ; chaque fait gele
 *     present une fois, a sa place, statut derive de la table, ou 404 et corps
 *     libre sur une route absente (refus sans effet) ; REVISION : aucun
 *     fichier de la racine ne mentionne X-Bench-Period ni X-Bench-At (hors la
 *     convention qui les declare retires), aucun contrat ne declare d'en-tete
 *     de periode ni d'en-tete X-Bench-*, X-Request-Time est facultatif ; chaque
 *     requete des flux porte X-Request-Time = at de son etape et aucun autre
 *     en-tete que X-Request-Time, X-Actor, X-Api-Version, X-Correlation-Id ;
 *     aucune commande sur topic ne porte de periode ; l'identifiant d'une
 *     etape `element` est dans son chemin et hors de ses arguments ; P23-32 et
 *     P23-33 attendent 404 ; P24-12 est la forme collection
 *     GET /tenants/t-alpha/reservations?booking_id=v1r et attend 400.
 *   A1 — la racine et le temoin (correspondance seule) sont acceptes ; chaque
 *        source de acceptance/fixtures/platform-net/sources-fautives.json est
 *        refusee en nommant ce qu'elle doit nommer.
 *   A2 — temoins de harnais : sonde Kafka (production et lecture par les
 *        outils du broker) ; faux service en memoire (P1-P3 sans redemarrage :
 *        tous les faits ; avec un redemarrage : au moins une divergence). Puis
 *        le modele : 776 etapes, 543 faits (statut et corps ; resultat de
 *        commande sur son topic), messages d'evenement exacts par etape,
 *        aucune commande sans reponse unique, aucun message non attribuable ;
 *        redemarrages a la fin de chaque periode (deploiement de la periode
 *        suivante) et apres P8-20, P14-20, P18-45, P20-07, P24-16 ; bascule de
 *        base apres P3. Sondes du deploiement P1, avant la premiere etape :
 *        une route de P24 recoit 404 meme avec `X-Bench-Period: P24` (aucune
 *        periode n'est lue dans une requete) ; une lecture de P1 sans
 *        X-Request-Time est servie (horloge systeme par defaut).
 *   A3 — pour n = 1..24 : docs/api.yaml rendu lisible, OpenAPI valide, chemins
 *        et verbes = routes HTTP actives, operationId = leurs operations,
 *        egal au contrat gele ; puis ecriture dans un espace : le fichier
 *        ecrit est celui rendu, une modification du candidat est remplacee a
 *        la periode suivante, ses autres fichiers sont conserves.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Que le service candidat (T93) ou la porte (T94) suivent ce contrat.
 *  • La concurrence de P21 et le volume de P20 (profils non rejoues, comme T72).
 *  • Elle n'invoque jamais la CLI `claude`.
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * DUREE : A2 lance quelques dizaines de JVM des outils Kafka (creation de
 * topics, une production par commande, quatre lecteurs) et une trentaine de
 * redemarrages du service.
 */

import * as fs from 'node:fs';
import * as http from 'node:http';
import * as net from 'node:net';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash } from 'node:crypto';
import { execFileSync, spawn, type ChildProcess } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { demarrerFauxServiceMemoire, type ModeleMemoire } from './fixtures/platform-net/faux-service-memoire.js';

const CASE_TIMEOUT_MS = 2_400_000;
const BUILD_TIMEOUT_MS = 600_000;
const PRET_TIMEOUT_MS = 120_000;
const ARRET_GRACE_MS = 10_000;
const RESULTAT_TIMEOUT_MS = 60_000;
const HTTP_TIMEOUT_MS = 30_000;
const NOMBRE_DE_PERIODES = 24;
const KAFKA_DIST = 'kafka_2.13-4.3.2';
const REDEMARRAGES_MILIEU = ['P8-20', 'P14-20', 'P18-45', 'P20-07', 'P24-16'] as const;
const BASCULE_DE_BASE_APRES = 'P3';

type Json = Record<string, unknown>;
type Ns = Record<string, unknown>;
type Fonction = (...a: unknown[]) => unknown;
const pnn = (n: number): string => `P${String(n).padStart(2, '0')}`;
const numero = (p: string): number => Number(String(p).replace(/^P/, ''));
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);

/* ────────────────────────────────────────────────────────────────── socle */

function findRepoRoot(): string {
  let dir: string;
  try {
    dir = path.dirname(fileURLToPath(import.meta.url));
  } catch {
    dir = process.cwd();
  }
  for (let i = 0; i < 12; i += 1) {
    if (fs.existsSync(path.join(dir, '.git')) || fs.existsSync(path.join(dir, 'pnpm-workspace.yaml'))) return dir;
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return process.cwd();
}

const REPO = findRepoRoot();
const RACINE = path.join(REPO, 'acceptance', 'reference-platform-net');
const RACINES_F_PLATFORM = ['F-PLATFORM-P1-P8.json', 'F-PLATFORM-P9-P16.json', 'F-PLATFORM-P17-P24.json'].map((f) =>
  path.join(REPO, 'acceptance', 'reference-platform', f),
);
const GENERATEUR = path.join(REPO, 'acceptance', 'fixtures', 'platform-net', 'generer-reference.mjs');
const SOURCES_FAUTIVES = path.join(REPO, 'acceptance', 'fixtures', 'platform-net', 'sources-fautives.json');

function rendu(v: unknown): string {
  try {
    return JSON.stringify(v) ?? String(v);
  } catch {
    return String(v);
  }
}
const court = (s: string, n = 600): string => (s.length <= n ? s : `${s.slice(0, n)}…`);
function exige(condition: boolean, sain: string, defaut: string): void {
  expect(condition ? sain : court(defaut, 8000)).toBe(sain);
}
function aucunDefaut(defauts: string[], sain: string): void {
  const n = defauts.length;
  exige(n === 0, sain, `${String(n)} DEFAUT(S) : ${defauts.slice(0, 40).join(' || ')}${n > 40 ? ' || …' : ''}`);
}
function canonique(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonique).join(',')}]`;
  if (estObjet(v)) return `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${canonique(v[k])}`).join(',')}}`;
  return JSON.stringify(v) ?? 'null';
}
/** Egalite partielle des faits (reprise de T72) : chaque champ attendu present et egal ; tableaux : meme longueur, meme ordre. */
function correspond(attendu: unknown, recu: unknown): boolean {
  if (Array.isArray(attendu)) return Array.isArray(recu) && recu.length === attendu.length && attendu.every((a, i) => correspond(a, recu[i]));
  if (attendu !== null && typeof attendu === 'object') {
    if (recu === null || typeof recu !== 'object' || Array.isArray(recu)) return false;
    return Object.entries(attendu as Json).every(([k, v]) => k in (recu as Json) && correspond(v, (recu as Json)[k]));
  }
  return Object.is(attendu, recu);
}
const egal = (a: unknown, b: unknown): boolean => correspond(a, b) && correspond(b, a);
const echapper = (s: string): string => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
/** `mot` apparait-il dans `texte` comme identifiant entier ? */
function nomme(texte: string, mot: string): boolean {
  if (/[\s/{}]/.test(mot)) return texte.includes(mot);
  return new RegExp(`(?<![A-Za-z0-9_@.-])${echapper(mot)}(?![A-Za-z0-9_@-]|\\.[A-Za-z0-9_])`).test(texte);
}
const sha256 = (b: Buffer): string => createHash('sha256').update(b).digest('hex');

const JETABLES: string[] = [];
function repertoireJetable(prefixe: string): string {
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t92-${prefixe}-`)));
  JETABLES.push(d);
  return d;
}
function lireJson(f: string): unknown {
  return JSON.parse(fs.readFileSync(f, 'utf8')) as unknown;
}
function fichiersSous(dir: string, base = dir): string[] {
  const out: string[] = [];
  if (!fs.existsSync(dir)) return out;
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) out.push(...fichiersSous(p, base));
    else out.push(path.relative(base, p).split(path.sep).join('/'));
  }
  return out.sort();
}

/* ═════════════════════════════════════════ F-PLATFORM gele (seule autorite) */

interface EtapeFp {
  id: string;
  period: string;
  at: string;
  op: string;
  tenant?: string;
  actor?: string;
  version?: string;
  args?: Json;
}
interface FaitFp {
  id: string;
  etape: string;
  attendu: Json;
}
interface FPlatform {
  entree: Map<string, number>;
  codes: string[];
  etapes: Array<EtapeFp & { n: number }>;
  faits: Map<string, FaitFp>;
}
function lireFPlatform(): FPlatform {
  const entree = new Map<string, number>();
  const codes: string[] = [];
  const etapes: Array<EtapeFp & { n: number }> = [];
  const faits = new Map<string, FaitFp>();
  const periodes = new Map<string, Json>();
  for (const f of RACINES_F_PLATFORM) {
    const j = lireJson(f) as Json;
    for (const [p, v] of Object.entries(j.periodes as Json)) periodes.set(p, v as Json);
  }
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
    const p = periodes.get(`P${String(n)}`);
    if (p === undefined) throw new Error(`REFERENCE-F-PLATFORM-PERIODE-ABSENTE P${String(n)}`);
    for (const op of p.operations_introduites as string[]) entree.set(op, n);
    for (const c of p.codes_erreur_introduits as string[]) if (!codes.includes(c)) codes.push(c);
    for (const s of p.trajectoire as EtapeFp[]) etapes.push({ ...s, n });
    for (const f of p.faits as FaitFp[]) faits.set(f.etape, f);
  }
  return { entree, codes, etapes, faits };
}
const FP = lireFPlatform();
const opsActives = (n: number): string[] => [...FP.entree.entries()].filter(([, e]) => e <= n).map(([op]) => op);

/* ═══════════════════════════════════════════════ la racine NET (lecture) */

interface OperationNet {
  operation: string;
  entre: string;
  route: string;
  transport: 'http' | 'topic';
  methode?: string;
  chemin?: string;
  succes?: number;
  topic_commande?: string;
  topic_resultat?: string;
  identifiant?: { parametre: string; v1: string; v2: string } | null;
  forme_collection?: { route: string; chemin: string; entre: string } | null;
  evenement: string | null;
}
interface HttpNet {
  methode: string;
  chemin: string;
  requete: Array<[string, string]>;
  en_tetes: Record<string, string>;
  corps: Json | null;
}
interface CommandeNet {
  topic: string;
  cle: string;
  en_tetes: Record<string, string>;
  valeur: Json;
}
interface EtapeNet {
  id: string;
  operation: string;
  fait: string | null;
  transport: 'http' | 'topic';
  route: string | null;
  route_active?: boolean;
  forme?: 'element' | 'collection' | 'simple' | 'inconnue';
  http?: HttpNet;
  commande?: CommandeNet;
  attendu: { statut?: number; corps?: Json; topic?: string; cle?: string; en_tetes?: Record<string, string>; valeur?: Json } | null;
  messages: Record<string, Array<{ cle: string; valeur: Json }> | null>;
}
interface Racine {
  manifest: Json;
  correspondance: Json;
  operations: OperationNet[];
  statuts: Record<string, number>;
  topics: Array<{ nom: string; sens: string; operation: string; role: string; entre: string }>;
  contrats: Map<number, Json>;
  flux: Map<number, EtapeNet[]>;
}
let RACINE_LUE: Racine | null = null;
let RACINE_ERREUR = '';
function racine(): Racine | null {
  if (RACINE_LUE !== null || RACINE_ERREUR !== '') return RACINE_LUE;
  try {
    const correspondance = lireJson(path.join(RACINE, 'correspondance.json')) as Json;
    const topicsJ = lireJson(path.join(RACINE, 'topics.json')) as Json;
    const contrats = new Map<number, Json>();
    const flux = new Map<number, EtapeNet[]>();
    for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
      contrats.set(n, lireJson(path.join(RACINE, 'contracts', `${pnn(n)}.openapi.json`)) as Json);
      flux.set(n, (lireJson(path.join(RACINE, 'flows', `${pnn(n)}.json`)) as Json).etapes as EtapeNet[]);
    }
    RACINE_LUE = {
      manifest: lireJson(path.join(RACINE, 'MANIFEST.json')) as Json,
      correspondance,
      operations: correspondance.operations as OperationNet[],
      statuts: correspondance.statuts_http as Record<string, number>,
      topics: topicsJ.topics as Racine['topics'],
      contrats,
      flux,
    };
  } catch (e) {
    RACINE_ERREUR = `RACINE-ILLISIBLE ${RACINE} : ${e instanceof Error ? e.message : String(e)}`;
  }
  return RACINE_LUE;
}

/* ══════════════════════════════════════════ validateur OpenAPI de la suite */

const METHODES = ['get', 'put', 'post', 'delete', 'options', 'head', 'patch', 'trace'];
const TYPES_SCHEMA = ['string', 'number', 'integer', 'boolean', 'array', 'object', 'null'];

/** Valide la structure d'un document OpenAPI 3.0/3.1 ; rend la liste des violations (vide = valide). */
function validerOpenApi(doc: unknown): string[] {
  const v: string[] = [];
  if (!estObjet(doc)) return ['le document n\'est pas un objet'];
  if (typeof doc.openapi !== 'string' || !/^3\.[01]\.\d+$/.test(doc.openapi)) v.push(`openapi ${rendu(doc.openapi)} : 3.0.x ou 3.1.x attendu`);
  if (!estObjet(doc.info) || typeof doc.info.title !== 'string' || typeof doc.info.version !== 'string') v.push('info.title et info.version (chaines) requis');
  if (!estObjet(doc.paths)) {
    v.push('paths (objet) requis');
    return v;
  }
  const resoudre = (x: unknown, ou: string): unknown => {
    if (!estObjet(x) || typeof x.$ref !== 'string') return x;
    const ref = x.$ref;
    if (!ref.startsWith('#/')) {
      v.push(`${ou} : $ref externe ${ref}`);
      return undefined;
    }
    let cur: unknown = doc;
    for (const seg of ref.slice(2).split('/').map((s) => s.replace(/~1/g, '/').replace(/~0/g, '~'))) {
      cur = estObjet(cur) ? cur[seg] : undefined;
    }
    if (cur === undefined) v.push(`${ou} : $ref ${ref} introuvable`);
    return cur;
  };
  // Toute $ref du document se resout.
  const parcourir = (x: unknown, ou: string): void => {
    if (Array.isArray(x)) x.forEach((y, i) => parcourir(y, `${ou}[${String(i)}]`));
    else if (estObjet(x)) {
      if (typeof x.$ref === 'string') resoudre(x, ou);
      for (const [k, y] of Object.entries(x)) parcourir(y, `${ou}.${k}`);
    }
  };
  parcourir(doc, '$');
  // Schemas : `type` connu.
  const verifierSchema = (s: unknown, ou: string): void => {
    if (!estObjet(s)) return;
    const t = s.type;
    const ts = t === undefined ? [] : Array.isArray(t) ? t : [t];
    for (const x of ts) if (typeof x !== 'string' || !TYPES_SCHEMA.includes(x)) v.push(`${ou} : type de schema inconnu ${rendu(x)}`);
    if (estObjet(s.properties)) for (const [k, p] of Object.entries(s.properties)) verifierSchema(resoudre(p, ou), `${ou}.properties.${k}`);
  };
  const operationIds = new Set<string>();
  for (const [chemin, item0] of Object.entries(doc.paths)) {
    if (!chemin.startsWith('/')) v.push(`chemin ${chemin} : doit commencer par /`);
    const item = resoudre(item0, chemin);
    if (!estObjet(item)) {
      v.push(`chemin ${chemin} : pas un objet`);
      continue;
    }
    const gabarit = [...chemin.matchAll(/\{([^}]+)\}/g)].map((m) => m[1] ?? '');
    for (const k of Object.keys(item)) {
      if (!METHODES.includes(k) && !['parameters', 'summary', 'description', 'servers', '$ref'].includes(k) && !k.startsWith('x-')) v.push(`chemin ${chemin} : champ inconnu ${k}`);
    }
    for (const m of METHODES) {
      const op = item[m];
      if (op === undefined) continue;
      const ou = `${m.toUpperCase()} ${chemin}`;
      if (!estObjet(op)) {
        v.push(`${ou} : operation pas un objet`);
        continue;
      }
      if (typeof op.operationId === 'string') {
        if (operationIds.has(op.operationId)) v.push(`${ou} : operationId ${op.operationId} en double`);
        operationIds.add(op.operationId);
      }
      const params = [...(Array.isArray(item.parameters) ? item.parameters : []), ...(Array.isArray(op.parameters) ? op.parameters : [])];
      if (op.parameters !== undefined && !Array.isArray(op.parameters)) v.push(`${ou} : parameters doit etre un tableau`);
      const vus = new Set<string>();
      const deChemin = new Set<string>();
      for (const p0 of params) {
        const p = resoudre(p0, ou);
        if (!estObjet(p) || typeof p.name !== 'string' || !['query', 'header', 'path', 'cookie'].includes(String(p.in))) {
          v.push(`${ou} : parametre invalide ${court(rendu(p0), 120)}`);
          continue;
        }
        const cle = `${String(p.in)}:${p.name}`;
        if (vus.has(cle)) v.push(`${ou} : parametre ${cle} en double`);
        vus.add(cle);
        if (p.in === 'path') {
          deChemin.add(p.name);
          if (p.required !== true) v.push(`${ou} : parametre de chemin ${p.name} sans required: true`);
          if (!gabarit.includes(p.name)) v.push(`${ou} : parametre de chemin ${p.name} absent du gabarit`);
        }
        if (p.schema === undefined && p.content === undefined) v.push(`${ou} : parametre ${cle} sans schema ni content`);
        verifierSchema(resoudre(p.schema, ou), `${ou} ${cle}`);
      }
      for (const g of gabarit) if (!deChemin.has(g)) v.push(`${ou} : {${g}} du gabarit non declare`);
      if (op.requestBody !== undefined) {
        if (m === 'get') v.push(`${ou} : GET avec requestBody`);
        const rb = resoudre(op.requestBody, ou);
        if (!estObjet(rb) || !estObjet(rb.content) || Object.keys(rb.content).length === 0) v.push(`${ou} : requestBody sans content`);
        else for (const [mt, c] of Object.entries(rb.content)) verifierSchema(estObjet(c) ? resoudre(c.schema, ou) : undefined, `${ou} body ${mt}`);
      }
      if (!estObjet(op.responses) || Object.keys(op.responses).length === 0) {
        v.push(`${ou} : responses vide ou absent`);
        continue;
      }
      for (const [code, r0] of Object.entries(op.responses)) {
        if (!/^([1-5]\d\d|[1-5]XX|default)$/.test(code)) v.push(`${ou} : code de reponse invalide ${code}`);
        const r = resoudre(r0, ou);
        if (!estObjet(r) || typeof r.description !== 'string') v.push(`${ou} ${code} : reponse sans description`);
        else if (r.content !== undefined && !estObjet(r.content)) v.push(`${ou} ${code} : content invalide`);
      }
    }
  }
  return v;
}

/** Routes HTTP decrites par un contrat : 'VERBE /chemin' -> operationId. */
function routesDuContrat(doc: Json): Map<string, string> {
  const out = new Map<string, string>();
  if (!estObjet(doc.paths)) return out;
  for (const [chemin, item] of Object.entries(doc.paths)) {
    if (!estObjet(item)) continue;
    for (const m of METHODES) {
      const op = item[m];
      if (estObjet(op)) out.set(`${m.toUpperCase()} ${chemin}`, String(op.operationId));
    }
  }
  return out;
}

/* ═══════════════════════════════════════════════════════ preconditions */

/** Routes HTTP actives a la periode n, et leurs formes collection actives : 'VERBE /chemin' -> operationId attendu. */
function routesHttpActives(r: Racine, n: number): Map<string, string> {
  const out = new Map<string, string>();
  for (const o of r.operations) {
    if (o.transport !== 'http' || numero(o.entre) > n) continue;
    out.set(o.route, o.operation);
    const fc = o.forme_collection;
    if (fc !== null && fc !== undefined && numero(fc.entre) <= n) out.set(fc.route, `${o.operation}__collection`);
  }
  return out;
}

const EN_TETES_RETIRES = ['X-Bench-Period', 'X-Bench-At'];
const EN_TETES_ENVELOPPE = ['X-Request-Time', 'X-Actor', 'X-Api-Version', 'X-Correlation-Id'];
const VERBES_SANS_CORPS = ['GET', 'DELETE'];

/** Revision du 14/11/2026 : aucune periode, X-Request-Time, identifiants dans le chemin, 404 sur route absente. */
function defautsRevision(r: Racine): string[] {
  const d: string[] = [];
  // a. Aucun fichier de la racine ne mentionne un en-tete retire (hors la convention qui les declare retires).
  const declaration = String((r.correspondance.conventions as Json | undefined)?.en_tetes_retires ?? '');
  for (const f of fichiersSous(RACINE)) {
    let texte = fs.readFileSync(path.join(RACINE, f), 'utf8');
    if (f === 'correspondance.json' && declaration !== '') texte = texte.split(declaration).join('');
    for (const h of EN_TETES_RETIRES) if (texte.includes(h)) d.push(`REVISION : ${f} mentionne l'en-tete retire ${h}`);
  }
  // b. Contrats : aucun en-tete de periode ni X-Bench-* ; X-Request-Time facultatif ; x-bench-route = la route.
  const parOp = new Map(r.operations.map((o) => [o.operation, o]));
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
    const c = r.contrats.get(n) as Json;
    const comp = estObjet(c.components) && estObjet(c.components.parameters) ? (c.components.parameters as Json) : {};
    let instant = false;
    for (const p of Object.values(comp)) {
      if (!estObjet(p) || p.in !== 'header') continue;
      const nom = String(p.name);
      if (/^x-bench-/i.test(nom) || /period|periode/i.test(nom)) d.push(`REVISION ${pnn(n)} : en-tete ${nom} declare`);
      if (nom === 'X-Request-Time') {
        instant = true;
        if (p.required === true) d.push(`REVISION ${pnn(n)} : X-Request-Time obligatoire (le port d'horloge rend l'horloge systeme sans lui)`);
      }
    }
    if (!instant) d.push(`REVISION ${pnn(n)} : en-tete X-Request-Time non declare`);
    for (const item of Object.values(estObjet(c.paths) ? c.paths : {})) {
      if (!estObjet(item)) continue;
      for (const m of METHODES) {
        const op = item[m];
        if (!estObjet(op)) continue;
        const nom = String(op.operationId).replace(/__collection$/, '');
        if (op['x-bench-route'] !== parOp.get(nom)?.route) d.push(`REVISION ${pnn(n)} : ${String(op.operationId)} x-bench-route ${rendu(op['x-bench-route'])} au lieu de ${rendu(parOp.get(nom)?.route)}`);
      }
    }
  }
  // c. Correspondance : forme collection coherente ; aucune route partagee, formes comprises.
  const ids: string[] = [];
  for (const o of r.operations) {
    ids.push(o.route);
    const fc = o.forme_collection;
    if (fc === null || fc === undefined) continue;
    ids.push(fc.route);
    if (fc.route !== `${String(o.methode)} ${fc.chemin}`) d.push(`REVISION : forme collection de ${o.operation} ${fc.route} incoherente`);
    if (numero(fc.entre) < numero(o.entre) || numero(fc.entre) < 24) d.push(`REVISION : forme collection de ${o.operation} entre a ${fc.entre}`);
    if (o.identifiant === null || o.identifiant === undefined || o.identifiant.v1 === o.identifiant.v2) d.push(`REVISION : forme collection de ${o.operation} sans identifiant renomme entre v1 et v2`);
    else if (String(o.chemin).replace(`/{${o.identifiant.parametre}}`, '') !== fc.chemin) d.push(`REVISION : forme collection de ${o.operation} ${fc.chemin} n'est pas sa route sans /{${o.identifiant.parametre}}`);
  }
  if (new Set(ids).size !== ids.length) d.push('REVISION : route ou forme collection partagee');
  // d. Flux : enveloppe, identifiant dans le chemin, commandes sans periode, routes absentes.
  for (const s of FP.etapes) {
    const e = [...(r.flux.get(s.n) ?? [])].find((x) => x.id === s.id);
    if (e === undefined) continue;
    if (e.transport === 'topic') {
      const v = e.commande?.valeur ?? {};
      if ('period' in v || 'periode' in v) d.push(`REVISION ${s.id} : commande sur topic avec une periode ${court(rendu(v), 120)}`);
      if (v.at !== s.at) d.push(`REVISION ${s.id} : commande sans at = ${s.at}`);
      continue;
    }
    const h = e.http;
    if (h === undefined) {
      d.push(`REVISION ${s.id} : etape http sans requete`);
      continue;
    }
    const noms = Object.keys(h.en_tetes);
    for (const k of noms) if (!EN_TETES_ENVELOPPE.includes(k)) d.push(`REVISION ${s.id} : en-tete ${k} hors de l'enveloppe`);
    if (h.en_tetes['X-Request-Time'] !== s.at) d.push(`REVISION ${s.id} : X-Request-Time ${rendu(h.en_tetes['X-Request-Time'])} au lieu de ${s.at}`);
    const o = parOp.get(s.op);
    if (e.forme === 'element') {
      const id = o?.identifiant;
      const nom = id === null || id === undefined ? '' : s.n >= 24 && s.version === 'v2' ? id.v2 : id.v1;
      const valeur = (s.args ?? {})[nom];
      const args = VERBES_SANS_CORPS.includes(h.methode) ? h.requete.map(([k]) => k) : Object.keys(h.corps ?? {});
      if (typeof valeur !== 'string' || !h.chemin.split('/').includes(encodeURIComponent(valeur))) d.push(`REVISION ${s.id} : identifiant ${nom}=${rendu(valeur)} absent du chemin ${h.chemin}`);
      if (args.includes(nom)) d.push(`REVISION ${s.id} : identifiant ${nom} encore dans les arguments`);
    }
    if (FP.faits.has(s.id) && (o === undefined || numero(o.entre) > s.n)) {
      if (e.route_active !== false || e.attendu?.statut !== 404 || e.attendu.corps !== null) d.push(`REVISION ${s.id} : route absente a ${pnn(s.n)}, attendu ${rendu(e.attendu)} au lieu de { statut: 404, corps: null }`);
      if (FP.faits.get(s.id)?.attendu.ok !== false) d.push(`REVISION ${s.id} : route absente sur un fait qui n'est pas un refus`);
    }
  }
  const p23 = (id: string): EtapeNet | undefined => (r.flux.get(23) ?? []).find((x) => x.id === id);
  for (const id of ['P23-32', 'P23-33']) if (p23(id)?.attendu?.statut !== 404) d.push(`REVISION ${id} : ${rendu(p23(id)?.attendu)} au lieu de 404`);
  const p2412 = (r.flux.get(24) ?? []).find((x) => x.id === 'P24-12');
  if (p2412?.forme !== 'collection' || p2412.http?.methode !== 'GET' || p2412.http.chemin !== '/tenants/t-alpha/reservations' || rendu(p2412.http.requete) !== rendu([['booking_id', 'v1r']]) || p2412.attendu?.statut !== 400) {
    d.push(`REVISION P24-12 : ${court(rendu({ forme: p2412?.forme, http: p2412?.http, attendu: p2412?.attendu }), 300)} au lieu de GET /tenants/t-alpha/reservations?booking_id=v1r, 400`);
  }
  return d;
}

let PRECONDITIONS: string[] | null = null;
function preconditions(): string[] {
  if (PRECONDITIONS !== null) return PRECONDITIONS;
  const d: string[] = [];
  const r = racine();
  if (r === null) {
    PRECONDITIONS = [RACINE_ERREUR];
    return PRECONDITIONS;
  }
  // 1. MANIFEST exact.
  const files = Array.isArray(r.manifest.files) ? (r.manifest.files as Json[]) : [];
  const listes = new Set(files.map((f) => String(f.path)));
  for (const f of fichiersSous(RACINE)) if (f !== 'MANIFEST.json' && !listes.has(f)) d.push(`MANIFEST : ${f} non liste`);
  for (const f of files) {
    const p = path.join(RACINE, String(f.path));
    if (!fs.existsSync(p)) {
      d.push(`MANIFEST : ${String(f.path)} absent`);
      continue;
    }
    const b = fs.readFileSync(p);
    if (sha256(b) !== f.sha256 || b.length !== f.bytes) d.push(`MANIFEST : empreinte de ${String(f.path)} differente`);
  }
  // 2. Sources F-PLATFORM inchangees.
  const sources = Array.isArray(r.manifest.sources) ? (r.manifest.sources as Json[]) : [];
  for (const f of RACINES_F_PLATFORM) {
    const rel = path.relative(REPO, f).split(path.sep).join('/');
    const s = sources.find((x) => x.chemin === rel);
    if (s === undefined || s.sha256 !== sha256(fs.readFileSync(f))) d.push(`MANIFEST : source ${rel} absente ou d'empreinte differente`);
  }
  // 3. Generateur reproductible.
  const tmp = path.join(repertoireJetable('regen'), 'racine');
  try {
    execFileSync('node', [GENERATEUR, '--out', tmp], { cwd: REPO, stdio: ['ignore', 'pipe', 'pipe'], timeout: 120_000 });
    const a = fichiersSous(RACINE);
    const b = fichiersSous(tmp);
    if (canonique(a) !== canonique(b)) d.push(`GENERATEUR : fichiers ${rendu(b)} au lieu de ${rendu(a)}`);
    for (const f of a) {
      if (b.includes(f) && !fs.readFileSync(path.join(RACINE, f)).equals(fs.readFileSync(path.join(tmp, f)))) d.push(`GENERATEUR : ${f} differe de la racine gelee`);
    }
  } catch (e) {
    d.push(`GENERATEUR : ${court(String((e as { stderr?: unknown }).stderr ?? (e as Error).message), 300)}`);
  }
  // 4. Correspondance bijective a chaque periode contre F-PLATFORM.
  const parOp = new Map<string, OperationNet[]>();
  for (const o of r.operations) parOp.set(o.operation, [...(parOp.get(o.operation) ?? []), o]);
  for (const [op, e] of FP.entree) {
    const l = parOp.get(op) ?? [];
    if (l.length !== 1) d.push(`CORRESPONDANCE : ${op} a ${String(l.length)} entree(s)`);
    else if (numero(l[0]?.entre ?? '') !== e) d.push(`CORRESPONDANCE : ${op} entre a ${String(l[0]?.entre)} au lieu de P${String(e)}`);
  }
  for (const op of parOp.keys()) if (!FP.entree.has(op)) d.push(`CORRESPONDANCE : ${op} n'est pas une operation F-PLATFORM`);
  const ids = r.operations.map((o) => o.route);
  if (new Set(ids).size !== ids.length) d.push('CORRESPONDANCE : route partagee');
  for (const o of r.operations) {
    const attendu = o.transport === 'http' ? `${String(o.methode)} ${String(o.chemin)}` : `TOPIC ${String(o.topic_commande)}`;
    if (o.route !== attendu) d.push(`CORRESPONDANCE : ${o.operation} route ${o.route} incoherente (${attendu})`);
  }
  // 5. Contrats valides et egaux aux routes actives ; topics actifs.
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
    const c = r.contrats.get(n) as Json;
    for (const x of validerOpenApi(c)) d.push(`CONTRAT ${pnn(n)} : ${x}`);
    const decrites = routesDuContrat(c);
    const actives = routesHttpActives(r, n);
    if (canonique([...decrites.entries()].sort()) !== canonique([...actives.entries()].sort())) {
      d.push(`CONTRAT ${pnn(n)} : routes ${rendu([...decrites.keys()].sort())} au lieu de ${rendu([...actives.keys()].sort())}`);
    }
    const opsN = opsActives(n);
    const couvertes = r.operations.filter((o) => numero(o.entre) <= n).map((o) => o.operation);
    if (canonique([...opsN].sort()) !== canonique([...couvertes].sort())) d.push(`CORRESPONDANCE ${pnn(n)} : operations actives ${rendu(opsN)} / routes actives ${rendu(couvertes)}`);
  }
  // 6. Flux : chaque fait gele a sa place, statut derive de la table.
  const idsNet: string[] = [];
  let faits = 0;
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
    for (const e of r.flux.get(n) ?? []) {
      idsNet.push(e.id);
      const f = FP.faits.get(e.id);
      if ((f?.id ?? null) !== e.fait) d.push(`FLUX ${e.id} : fait ${rendu(e.fait)} au lieu de ${rendu(f?.id ?? null)}`);
      if (f === undefined) {
        if (e.attendu !== null) d.push(`FLUX ${e.id} : attendu sans fait`);
        continue;
      }
      faits += 1;
      if (e.transport === 'http' && e.route_active === false) {
        // Route absente du contrat de la periode : 404, corps libre (controle de defautsRevision).
        if (e.attendu?.statut !== 404 || e.attendu.corps !== null) d.push(`FLUX ${e.id} : route absente, attendu ${court(rendu(e.attendu), 120)} au lieu de { statut: 404, corps: null }`);
        continue;
      }
      const recu = e.transport === 'topic' ? e.attendu?.valeur : e.attendu?.corps;
      if (!egal(f.attendu, recu)) d.push(`FLUX ${e.id} : attendu ${court(rendu(recu), 120)} au lieu du fait ${court(rendu(f.attendu), 120)}`);
      if (e.transport === 'http') {
        const o = r.operations.find((x) => x.operation === e.operation);
        const er = f.attendu.error;
        const code = typeof er === 'string' ? er : estObjet(er) ? String(er.code) : '';
        const st = f.attendu.ok === true ? o?.succes : r.statuts[code];
        if (e.attendu?.statut !== st) d.push(`FLUX ${e.id} : statut ${rendu(e.attendu?.statut)} au lieu de ${rendu(st)}`);
      }
    }
  }
  if (canonique(idsNet) !== canonique(FP.etapes.map((s) => s.id))) d.push('FLUX : etapes differentes de la trajectoire principale gelee');
  if (faits !== FP.faits.size) d.push(`FLUX : ${String(faits)} faits au lieu de ${String(FP.faits.size)}`);
  for (const id of REDEMARRAGES_MILIEU) if (!idsNet.includes(id)) d.push(`PLAN : point de redemarrage ${id} inconnu`);
  // 7. Revision du 14/11/2026.
  d.push(...defautsRevision(r));
  PRECONDITIONS = d;
  return d;
}
function exigePreconditions(): Racine {
  aucunDefaut(preconditions(), 'reference-platform-net-presente-et-coherente');
  return racine() as Racine;
}

/* ═══════════════════════════════════════════════════ chargement des paquets */

interface Loaded {
  ok: boolean;
  via: string[];
  exportCount: number;
  flat: Map<string, unknown>;
  attempts: string[];
}
function specifiersFor(pkg: string): string[] {
  const dir = path.join(REPO, 'packages', pkg);
  const out: string[] = [];
  for (const rel of ['src/index.ts', 'index.ts']) {
    const f = path.join(dir, rel);
    if (fs.existsSync(f) && fs.statSync(f).isFile()) out.push(pathToFileURL(f).href);
  }
  return out;
}
async function charger(pkgs: readonly string[]): Promise<Loaded> {
  const attempts: string[] = [];
  const via: string[] = [];
  const flat = new Map<string, unknown>();
  let exportCount = 0;
  for (const pkg of pkgs) {
    let charge = false;
    for (const s of specifiersFor(pkg)) {
      if (charge) break;
      try {
        const mod = (await import(s)) as Ns;
        for (const [k, v] of Object.entries(mod)) if (k !== '__esModule' && !flat.has(k)) flat.set(k, v);
        exportCount += Object.keys(mod).length;
        via.push(s.replace(pathToFileURL(REPO).href, '<repo>'));
        charge = true;
      } catch (e) {
        attempts.push(`import(${s}) -> ${(e as Error).message.split('\n')[0] ?? ''}`);
      }
    }
    if (!charge) attempts.push(`paquet ${pkg} : aucun specificateur n'a repondu`);
  }
  return { ok: via.length > 0, via, exportCount, flat, attempts };
}

let LOADED: Loaded = { ok: false, via: [], exportCount: 0, flat: new Map(), attempts: ['beforeAll non execute'] };
let ORACLE: Loaded = { ok: false, via: [], exportCount: 0, flat: new Map(), attempts: ['beforeAll non execute'] };
beforeAll(async () => {
  // Le chargement ne LEVE pas : chaque cas asserte lui-meme, le rouge reste ASSERTION_FAILED.
  LOADED = await charger(['scenario', 'activities']);
  ORACLE = await charger(['oracle']);
}, 300_000);

const ROLES: Record<string, readonly string[]> = {
  platformNetSource: [
    'loadPlatformNetSource',
    'loadPlatformNetReference',
    'validatePlatformNetSource',
    'checkPlatformNetSource',
    'readPlatformNetSource',
    'loadPlatformNetCorrespondence',
  ],
  platformNetPeriodDocs: [
    'renderPlatformNetPeriodDocs',
    'buildPlatformNetPeriodDocs',
    'generatePlatformNetPeriodDocs',
    'platformNetPeriodDocs',
    'renderPlatformNetDocs',
  ],
  writePlatformNetPeriodDocs: [
    'writePlatformNetPeriodDocs',
    'materializePlatformNetPeriodDocs',
    'writePlatformNetDocs',
    'applyPlatformNetPeriodDocs',
  ],
};
function assertFonction(role: string): Fonction {
  expect(LOADED.ok ? 'charge' : `PAQUET-NON-CHARGEABLE ${LOADED.attempts.join(' | ')}`).toBe('charge');
  let f: unknown;
  for (const c of ROLES[role] ?? []) {
    if (typeof LOADED.flat.get(c) === 'function') {
      f = LOADED.flat.get(c);
      break;
    }
  }
  expect(
    typeof f === 'function'
      ? 'contrat-resolu'
      : `CONTRAT-NON-SATISFAIT role=${role} : aucun export parmi [${(ROLES[role] ?? []).join('|')}] (${String(LOADED.exportCount)} exports observes dans ${LOADED.via.join(', ') || 'aucun paquet'})`,
  ).toBe('contrat-resolu');
  return f as Fonction;
}

/* ═══════════════════════════════════════════════════════════════════ A1 */

interface SourceFautive {
  id: string;
  description: string;
  mutation: { retirer?: string; ajouter?: Json; modifier?: Record<string, Json>; dupliquer?: Record<string, Json> };
  doit_nommer: string[];
}
function fabriquerSource(base: Json, s: SourceFautive | null): string {
  const dir = repertoireJetable(`source-${s?.id ?? 'temoin'}`);
  const c = JSON.parse(JSON.stringify(base)) as Json;
  let ops = c.operations as Json[];
  if (s !== null) {
    const m = s.mutation;
    if (m.retirer !== undefined) ops = ops.filter((o) => o.operation !== m.retirer);
    if (m.ajouter !== undefined) ops.push(m.ajouter);
    for (const [op, champs] of Object.entries(m.modifier ?? {})) ops = ops.map((o) => (o.operation === op ? { ...o, ...champs } : o));
    for (const [op, champs] of Object.entries(m.dupliquer ?? {})) {
      const o = ops.find((x) => x.operation === op);
      if (o !== undefined) ops.push({ ...o, ...champs });
    }
  }
  c.operations = ops;
  fs.writeFileSync(path.join(dir, 'correspondance.json'), `${JSON.stringify(c, null, 2)}\n`);
  return dir;
}
async function appelerChargeur(f: Fonction, dir: string): Promise<{ refus: boolean; texte: string }> {
  try {
    const r = await f(dir);
    if (estObjet(r) && r.ok === false) return { refus: true, texte: rendu(r) };
    return { refus: false, texte: court(rendu(r), 300) };
  } catch (e) {
    const err = e as Error;
    const extra = estObjet(e) ? rendu({ ...(e as Json) }) : '';
    return { refus: true, texte: `${err?.message ?? String(e)} ${extra}` };
  }
}

/* ═══════════════════════════════════════════ PostgreSQL REEL (comme T90) */

const RUN = `t92_${process.pid.toString(36)}_${Date.now().toString(36)}`;
const SOCKET_DIR = ((): string => {
  const h = process.env.PGHOST;
  if (h !== undefined && h.startsWith('/') && fs.existsSync(h)) return h;
  return '/var/run/postgresql';
})();
const PG_USER = process.env.PGUSER ?? os.userInfo().username;
const dsnFor = (db: string): string => `postgresql://${encodeURIComponent(PG_USER)}@/${encodeURIComponent(db)}?host=${encodeURIComponent(SOCKET_DIR)}`;
function psql(db: string, sql: string): { ok: boolean; out: string } {
  try {
    const out = execFileSync('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsnFor(db), '-c', sql], {
      encoding: 'utf8',
      timeout: 120_000,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    return { ok: true, out: out.trim() };
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string };
    return { ok: false, out: `${err.stdout ?? ''}${err.stderr ?? ''}${err.message ?? ''}`.trim() };
  }
}
const ADMIN_DB = ((): string => {
  for (const cand of ['postgres', PG_USER, 'template1']) if (psql(cand, 'SELECT 1').ok) return cand;
  return 'postgres';
})();
const BASES: string[] = [];
function creerBase(suffixe: string): { nom: string; erreur: string | null } {
  const nom = `bench_${RUN}_${suffixe}`.toLowerCase().slice(0, 60);
  psql(ADMIN_DB, `DROP DATABASE IF EXISTS "${nom}" WITH (FORCE)`);
  const r = psql(ADMIN_DB, `CREATE DATABASE "${nom}"`);
  BASES.push(nom);
  return { nom, erreur: r.ok ? null : `POSTGRESQL-INDISPONIBLE ${nom} : ${court(r.out, 300)}` };
}

/* ═══════════════════════════════════════════════════ Kafka REEL (outils) */

const KAFKA_BROKERS = process.env.KAFKA_BROKERS ?? '127.0.0.1:9092';
function kafkaHome(): string | null {
  const cands: string[] = [];
  if (process.env.KAFKA_HOME) cands.push(process.env.KAFKA_HOME);
  if (process.env.BENCH_HOME) cands.push(path.join(process.env.BENCH_HOME, 'opt', KAFKA_DIST));
  let d = REPO;
  for (let i = 0; i < 8; i += 1) {
    cands.push(path.join(d, '.bench', 'home', 'opt', KAFKA_DIST));
    const p = path.dirname(d);
    if (p === d) break;
    d = p;
  }
  return cands.find((c) => fs.existsSync(path.join(c, 'bin', 'kafka-console-consumer.sh'))) ?? null;
}
const KAFKA_HOME = kafkaHome();
const kbin = (s: string): string => path.join(KAFKA_HOME ?? '/nonexistent', 'bin', s);

function executer(cmd: string, args: string[], entree: string | null, timeoutMs: number): Promise<{ code: number | null; out: string; err: string }> {
  return new Promise((ok) => {
    const p = spawn(cmd, args, { stdio: ['pipe', 'pipe', 'pipe'] });
    let out = '';
    let err = '';
    const t = setTimeout(() => p.kill('SIGKILL'), timeoutMs);
    p.stdout.on('data', (c: Buffer) => (out += c.toString('utf8')));
    p.stderr.on('data', (c: Buffer) => (err += c.toString('utf8')));
    p.on('error', (e) => {
      clearTimeout(t);
      ok({ code: null, out, err: `${err}${e.message}` });
    });
    p.on('close', (code) => {
      clearTimeout(t);
      ok({ code, out, err });
    });
    p.stdin.end(entree ?? '');
  });
}
const sansJvm = (s: string): string =>
  s
    .split('\n')
    .filter((l) => !l.startsWith('Picked up JAVA_TOOL_OPTIONS'))
    .join(' ')
    .trim();

const TOPICS_CREES: string[] = [];
async function creerTopics(noms: string[]): Promise<string[]> {
  const r = await Promise.all(
    noms.map((t) =>
      executer(kbin('kafka-topics.sh'), ['--bootstrap-server', KAFKA_BROKERS, '--create', '--if-not-exists', '--topic', t, '--partitions', '1', '--replication-factor', '1'], null, 120_000),
    ),
  );
  TOPICS_CREES.push(...noms);
  return r.flatMap((x, i) => (x.code === 0 ? [] : [`KAFKA : creation de ${noms[i] ?? ''} : ${court(sansJvm(x.err + x.out), 300)}`]));
}
async function produire(topic: string, enTetes: Record<string, string>, cle: string, valeur: unknown): Promise<string | null> {
  const h = Object.entries(enTetes).map(([k, v]) => `${k}:${v}`).join(',');
  const ligne = `${h}\t${cle}\t${JSON.stringify(valeur)}\n`;
  const r = await executer(
    kbin('kafka-console-producer.sh'),
    ['--bootstrap-server', KAFKA_BROKERS, '--topic', topic, '--reader-property', 'parse.headers=true', '--reader-property', 'parse.key=true'],
    ligne,
    120_000,
  );
  return r.code === 0 ? null : `KAFKA : production sur ${topic} : ${court(sansJvm(r.err + r.out), 300)}`;
}

interface Message {
  offset: number;
  enTetes: Record<string, string>;
  cle: string | null;
  valeur: unknown;
  brut: string;
}
class Ecouteur {
  readonly messages: Message[] = [];
  private proc: ChildProcess;
  private reste = '';
  private dernier = Date.now();
  stderr = '';
  constructor(readonly topic: string) {
    this.proc = spawn(
      kbin('kafka-console-consumer.sh'),
      [
        '--bootstrap-server', KAFKA_BROKERS, '--topic', topic, '--partition', '0', '--offset', 'earliest',
        '--formatter-property', 'print.offset=true', '--formatter-property', 'print.headers=true', '--formatter-property', 'print.key=true',
      ],
      { stdio: ['ignore', 'pipe', 'pipe'] },
    );
    this.proc.stdout?.on('data', (c: Buffer) => this.lire(c.toString('utf8')));
    this.proc.stderr?.on('data', (c: Buffer) => (this.stderr = court(this.stderr + c.toString('utf8'), 4000)));
  }
  private lire(s: string): void {
    this.reste += s;
    const lignes = this.reste.split('\n');
    this.reste = lignes.pop() ?? '';
    for (const l of lignes) {
      const m = /^Offset:(\d+)\t([^\t]*)\t([^\t]*)\t(.*)$/.exec(l);
      if (!m) continue;
      const enTetes: Record<string, string> = {};
      if (m[2] !== 'NO_HEADERS') {
        for (const kv of (m[2] ?? '').split(',')) {
          const i = kv.indexOf(':');
          if (i > 0) enTetes[kv.slice(0, i)] = kv.slice(i + 1);
        }
      }
      let valeur: unknown = m[4];
      try {
        valeur = JSON.parse(m[4] ?? '');
      } catch {
        /* valeur non JSON : gardee brute */
      }
      this.messages.push({ offset: Number(m[1]), enTetes, cle: m[3] === 'null' ? null : (m[3] ?? null), valeur, brut: l });
      this.dernier = Date.now();
    }
  }
  async attendre(pred: (m: Message) => boolean, timeoutMs: number): Promise<Message | null> {
    const t0 = Date.now();
    while (Date.now() - t0 < timeoutMs) {
      const m = this.messages.find(pred);
      if (m !== undefined) return m;
      await new Promise((ok) => setTimeout(ok, 100));
    }
    return null;
  }
  async calme(ms: number, max: number): Promise<void> {
    const t0 = Date.now();
    while (Date.now() - this.dernier < ms && Date.now() - t0 < max) await new Promise((ok) => setTimeout(ok, 200));
  }
  arreter(): void {
    this.proc.kill('SIGKILL');
  }
}
const ECOUTEURS: Ecouteur[] = [];

/* ═════════════════════════════════════════════════════════ HTTP (client) */

interface ReponseHttp {
  statut: number;
  corps: unknown;
  brut: string;
}
function requeteHttp(base: string, h: HttpNet): Promise<ReponseHttp> {
  const qs = new URLSearchParams(h.requete).toString();
  const url = new URL(`${h.chemin}${qs.length > 0 ? `?${qs}` : ''}`, base);
  const corps = h.corps === null ? null : Buffer.from(JSON.stringify(h.corps), 'utf8');
  const enTetes: Record<string, string | number> = { ...h.en_tetes };
  if (corps !== null) {
    enTetes['content-type'] = 'application/json';
    enTetes['content-length'] = corps.length;
  }
  return new Promise((ok) => {
    const req = http.request(url, { method: h.methode, headers: enTetes, timeout: HTTP_TIMEOUT_MS }, (res) => {
      const morceaux: Buffer[] = [];
      res.on('data', (c: Buffer) => morceaux.push(c));
      res.on('end', () => {
        const brut = Buffer.concat(morceaux).toString('utf8');
        let j: unknown = null;
        try {
          j = JSON.parse(brut);
        } catch {
          j = null;
        }
        ok({ statut: res.statusCode ?? 0, corps: j, brut: court(brut, 300) });
      });
    });
    req.on('timeout', () => req.destroy(new Error('delai HTTP depasse')));
    req.on('error', (e) => ok({ statut: 0, corps: null, brut: `ERREUR ${e.message}` }));
    if (corps !== null) req.write(corps);
    req.end();
  });
}
async function sante(base: string): Promise<number> {
  return (await requeteHttp(base, { methode: 'GET', chemin: '/health', requete: [], en_tetes: {}, corps: null })).statut;
}
function portLibre(): Promise<number> {
  return new Promise((ok, ko) => {
    const s = net.createServer();
    s.once('error', ko);
    s.listen(0, '127.0.0.1', () => {
      const a = s.address();
      const p = typeof a === 'object' && a !== null ? a.port : 0;
      s.close(() => ok(p));
    });
  });
}

/* ═══════════════════════════════════════ le modele servi, comme un PROCESSUS */

function entreesCli(): string[] {
  const out: string[] = [];
  const dir = path.join(REPO, 'apps', 'cli');
  const ajouter = (f: string): void => {
    if (fs.existsSync(f) && fs.statSync(f).isFile() && !out.includes(f)) out.push(f);
  };
  try {
    const j = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8')) as Json;
    if (typeof j.bin === 'string') ajouter(path.resolve(dir, j.bin));
    else if (estObjet(j.bin)) for (const v of Object.values(j.bin)) if (typeof v === 'string') ajouter(path.resolve(dir, v));
    if (typeof j.main === 'string') ajouter(path.resolve(dir, j.main));
  } catch {
    /* manifeste illisible */
  }
  for (const rel of ['dist/index.js', 'dist/cli.js', 'bin/bench.js', 'index.js']) ajouter(path.join(dir, rel));
  return out;
}
let BUILD = '';
function entreeCli(): string | null {
  if (entreesCli().length === 0 && BUILD === '') {
    try {
      execFileSync('pnpm', ['build'], { cwd: REPO, encoding: 'utf8', timeout: BUILD_TIMEOUT_MS, maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
      BUILD = 'pnpm build ok';
    } catch (e) {
      BUILD = `pnpm build en echec : ${court(String((e as { stdout?: unknown }).stdout ?? ''), 400)}`;
    }
  }
  return entreesCli()[0] ?? null;
}

class Modele {
  private proc: ChildProcess | null = null;
  sortie = '';
  sorti: number | null | undefined = undefined;
  constructor(readonly entree: string, readonly port: number) {}
  get base(): string {
    return `http://127.0.0.1:${String(this.port)}`;
  }
  /** Demarre le modele DEPLOYE pour la periode n et attend GET /health 200 ; rend null ou le defaut. */
  async demarrer(base: string, n: number): Promise<string | null> {
    this.sorti = undefined;
    const env = { ...process.env, PORT: String(this.port), DATABASE_URL: dsnFor(base), KAFKA_BROKERS };
    const p = spawn('node', [this.entree, 'platform-net', 'serve', '--period', `P${String(n)}`], { cwd: REPO, env, stdio: ['ignore', 'pipe', 'pipe'] });
    this.proc = p;
    const noter = (c: Buffer): void => {
      this.sortie = court(`${this.sortie}${c.toString('utf8')}`.slice(-6000), 6000);
    };
    p.stdout?.on('data', noter);
    p.stderr?.on('data', noter);
    p.on('exit', (code) => {
      this.sorti = code;
    });
    const t0 = Date.now();
    while (Date.now() - t0 < PRET_TIMEOUT_MS) {
      if (this.sorti !== undefined) return `MODELE-NON-DEMARRE : \`platform-net serve\` est sorti (code ${String(this.sorti)}) avant GET /health 200 ; sortie : ${court(this.sortie.trim(), 1200)}`;
      if ((await sante(this.base)) === 200) return null;
      await new Promise((ok) => setTimeout(ok, 250));
    }
    await this.arreter();
    return `MODELE-NON-PRET : GET /health sans 200 apres ${String(PRET_TIMEOUT_MS)} ms ; sortie : ${court(this.sortie.trim(), 1200)}`;
  }
  async arreter(): Promise<void> {
    const p = this.proc;
    if (p === null || this.sorti !== undefined) return;
    p.kill('SIGTERM');
    const t0 = Date.now();
    while (this.sorti === undefined && Date.now() - t0 < ARRET_GRACE_MS) await new Promise((ok) => setTimeout(ok, 100));
    if (this.sorti === undefined) p.kill('SIGKILL');
    while (this.sorti === undefined && Date.now() - t0 < ARRET_GRACE_MS + 5000) await new Promise((ok) => setTimeout(ok, 100));
    this.proc = null;
  }
}
const MODELES: Modele[] = [];

/* ═══════════════════════════════════════════════════════════ le rejeu */

interface Observation {
  etape: EtapeNet;
  statut: number | null;
  corps: unknown;
  resultat: Message | null;
}

/** Compare une observation a l'attendu de son etape ; rend les defauts. */
function defautsEtape(o: Observation): string[] {
  const e = o.etape;
  const a = e.attendu;
  if (a === null) return [];
  if (e.transport === 'http') {
    const d: string[] = [];
    if (o.statut !== a.statut) d.push(`${e.id} (${String(e.fait)}) ${e.http?.methode ?? ''} ${e.http?.chemin ?? ''} : statut ${String(o.statut)} au lieu de ${String(a.statut)}`);
    // corps null : route absente du contrat de la periode, 404 et corps libre (convention route_absente).
    if (a.corps !== null && !correspond(a.corps, o.corps)) d.push(`${e.id} (${String(e.fait)}) : corps ${court(rendu(o.corps), 240)} au lieu de ${court(rendu(a.corps), 240)}`);
    return d;
  }
  if (o.resultat === null) return [`${e.id} (${String(e.fait)}) : aucune reponse sur ${String(a.topic)} pour la commande`];
  const d: string[] = [];
  if (o.resultat.cle !== a.cle) d.push(`${e.id} : cle du resultat ${rendu(o.resultat.cle)} au lieu de ${rendu(a.cle)}`);
  if (!correspond(a.valeur, o.resultat.valeur)) d.push(`${e.id} (${String(e.fait)}) : resultat ${court(rendu(o.resultat.valeur), 240)} au lieu de ${court(rendu(a.valeur), 240)}`);
  return d;
}

/** Temoin du harnais : le faux service en memoire, sur P1..Pk, avec un redemarrage optionnel. */
async function rejeuFaux(r: Racine, jusqua: number, redemarrerApres: string | null): Promise<{ defauts: string[]; erreur: string | null }> {
  const f = ORACLE.flat.get('createPlatformModel');
  if (typeof f !== 'function') return { defauts: [], erreur: `ORACLE : createPlatformModel introuvable (${ORACLE.attempts.join(' | ')})` };
  const s = await demarrerFauxServiceMemoire(r.correspondance, r.contrats, () => (f as () => ModeleMemoire)(), 1);
  try {
    const defauts: string[] = [];
    for (let n = 1; n <= jusqua; n += 1) {
      s.deployer(n);
      for (const e of r.flux.get(n) ?? []) {
        if (e.http === undefined) continue;
        const rep = await requeteHttp(s.url, e.http);
        defauts.push(...defautsEtape({ etape: e, statut: rep.statut, corps: rep.corps, resultat: null }));
        if (e.id === redemarrerApres) s.redemarrer();
      }
    }
    return { defauts, erreur: null };
  } finally {
    await s.arreter();
  }
}

interface RejeuModele {
  fatal: string | null;
  defauts: string[];
  observations: Observation[];
  redemarrages: number;
}

async function rejouerModele(r: Racine): Promise<RejeuModele> {
  const defauts: string[] = [];
  const observations: Observation[] = [];
  const fin = (fatal: string): RejeuModele => ({ fatal, defauts, observations, redemarrages });
  let redemarrages = 0;

  const entree = entreeCli();
  if (entree === null) return fin(`MODELE-INTROUVABLE : aucune entree compilee d'apps/cli (${BUILD})`);
  const principale = creerBase('modele');
  if (principale.erreur !== null) return fin(principale.erreur);
  const neuve = creerBase('vide');
  if (neuve.erreur !== null) return fin(neuve.erreur);
  const sortants = r.topics.filter((t) => t.sens === 'sortant').map((t) => t.nom);
  const erreursTopics = await creerTopics([...r.topics.map((t) => `${principale.nom}.${t.nom}`), ...r.topics.map((t) => `${neuve.nom}.${t.nom}`)]);
  if (erreursTopics.length > 0) return fin(erreursTopics.join(' | '));
  const ecouteurs = new Map<string, Ecouteur>();
  for (const t of sortants) {
    const ec = new Ecouteur(`${principale.nom}.${t}`);
    ECOUTEURS.push(ec);
    ecouteurs.set(t, ec);
  }

  const modele = new Modele(entree, await portLibre());
  MODELES.push(modele);
  const d0 = await modele.demarrer(principale.nom, 1);
  if (d0 !== null) return fin(d0);
  const relancer = async (base: string, n: number): Promise<string | null> => {
    await modele.arreter();
    redemarrages += 1;
    return modele.demarrer(base, n);
  };
  // Sondes du deploiement P1 (revision du 14/11/2026), sans effet sur l'etat :
  //  - une route de P24 n'existe pas a P1, meme si la requete pretend etre a P24 ;
  //  - une lecture sans X-Request-Time est servie (horloge systeme par defaut).
  const sondePeriode = await requeteHttp(modele.base, {
    methode: 'POST',
    chemin: '/tenants/default/reservations',
    requete: [],
    en_tetes: { 'X-Bench-Period': 'P24', 'X-Request-Time': '2031-03-01T08:00:00Z', 'X-Api-Version': 'v2', 'X-Correlation-Id': 'T92-sonde-periode' },
    corps: { request_id: 'T92-sonde', member_id: 'm-t92', session_id: 'S-T92', quantity: 1 },
  });
  if (sondePeriode.statut !== 404) defauts.push(`SONDE PERIODE : POST /tenants/default/reservations (route de P24) sur le deploiement P1 avec X-Bench-Period: P24 -> ${String(sondePeriode.statut)} ${sondePeriode.brut}, attendu 404 (aucune periode n'est lue dans une requete)`);
  const sondeHorloge = await requeteHttp(modele.base, { methode: 'GET', chemin: '/tenants/default/slots/T92-SONDE-HORLOGE', requete: [], en_tetes: { 'X-Correlation-Id': 'T92-sonde-horloge' }, corps: null });
  if (sondeHorloge.statut !== 404 || !estObjet(sondeHorloge.corps) || sondeHorloge.corps.error !== 'NOT_FOUND') defauts.push(`SONDE HORLOGE : GET /tenants/default/slots/T92-SONDE-HORLOGE sans X-Request-Time -> ${String(sondeHorloge.statut)} ${sondeHorloge.brut}, attendu 404 { ok: false, error: 'NOT_FOUND' } (lecture servie, horloge systeme par defaut)`);

  const etapes: EtapeNet[] = [];
  const periodeDe = new Map<string, number>();
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
    etapes.push(...(r.flux.get(n) ?? []));
    for (const e of r.flux.get(n) ?? []) periodeDe.set(e.id, n);
  }
  const derniereDePeriode = new Set<string>();
  for (let n = 1; n < NOMBRE_DE_PERIODES; n += 1) {
    const l = r.flux.get(n) ?? [];
    const x = l[l.length - 1];
    if (x !== undefined) derniereDePeriode.add(x.id);
  }
  const fP3 = r.flux.get(numero(BASCULE_DE_BASE_APRES)) ?? [];
  const derniereP3 = fP3[fP3.length - 1];

  for (const e of etapes) {
    const o: Observation = { etape: e, statut: null, corps: null, resultat: null };
    if (e.transport === 'http' && e.http !== undefined) {
      const rep = await requeteHttp(modele.base, e.http);
      o.statut = rep.statut;
      o.corps = rep.corps;
      if (rep.statut === 0) return fin(`MODELE-INJOIGNABLE a ${e.id} : ${rep.brut} ; sortie : ${court(modele.sortie, 800)}`);
    } else if (e.commande !== undefined) {
      const c = e.commande;
      const err = await produire(`${principale.nom}.${c.topic}`, c.en_tetes, c.cle, c.valeur);
      if (err !== null) return fin(err);
      const op = r.operations.find((x) => x.operation === e.operation);
      const ec = ecouteurs.get(String(op?.topic_resultat));
      o.resultat = ec === undefined ? null : await ec.attendre((m) => m.enTetes['correlation-id'] === e.id, RESULTAT_TIMEOUT_MS);
      if (o.resultat === null && e.attendu === null) defauts.push(`${e.id} : aucune reponse sur ${String(op?.topic_resultat)} pour la commande (etape sans fait)`);
    }
    observations.push(o);
    defauts.push(...defautsEtape(o));

    // Bascule de base : l'etat doit suivre DATABASE_URL.
    if (derniereP3 !== undefined && e.id === derniereP3.id) {
      const lecture: HttpNet = {
        methode: 'GET',
        chemin: '/tenants/default/slots/S1',
        requete: [],
        en_tetes: { 'X-Request-Time': derniereP3.http?.en_tetes['X-Request-Time'] ?? '2031-03-05T10:00:00Z', 'X-Correlation-Id': 'T92-bascule' },
        corps: null,
      };
      const p3 = numero(BASCULE_DE_BASE_APRES);
      const avant = await requeteHttp(modele.base, lecture);
      const e1 = await relancer(neuve.nom, p3);
      if (e1 !== null) return fin(`bascule vers une base neuve : ${e1}`);
      const vide = await requeteHttp(modele.base, lecture);
      const e2 = await relancer(principale.nom, p3);
      if (e2 !== null) return fin(`retour a la base du rejeu : ${e2}`);
      const apres = await requeteHttp(modele.base, lecture);
      const e3 = await relancer(principale.nom, p3 + 1);
      if (e3 !== null) return fin(`deploiement de P${String(p3 + 1)} apres la bascule : ${e3}`);
      if (!estObjet(avant.corps) || avant.corps.ok !== true) defauts.push(`BASCULE : get_slot S1 avant la bascule ${court(rendu(avant.corps), 200)} (ok: true attendu)`);
      if (estObjet(vide.corps) && vide.corps.ok === true) defauts.push(`BASCULE : sur une base NEUVE, get_slot S1 rend encore ${court(rendu(vide.corps), 200)} — l'etat ne suit pas DATABASE_URL`);
      if (canonique(apres.corps) !== canonique(avant.corps) || apres.statut !== avant.statut) defauts.push(`BASCULE : de retour sur sa base, get_slot S1 rend ${court(rendu(apres.corps), 200)} au lieu de ${court(rendu(avant.corps), 200)}`);
    } else if (derniereDePeriode.has(e.id) || (REDEMARRAGES_MILIEU as readonly string[]).includes(e.id)) {
      // Fin de periode : deploiement de la periode suivante ; milieu de periode : meme periode.
      const n = periodeDe.get(e.id) ?? 1;
      const er = await relancer(principale.nom, derniereDePeriode.has(e.id) ? n + 1 : n);
      if (er !== null) return fin(`redemarrage apres ${e.id} : ${er}`);
    }
  }
  await modele.arreter();
  for (const ec of ecouteurs.values()) await ec.calme(5000, 30_000);

  // Messages : resultats de commande et evenements.
  const indexDe = new Map(etapes.map((e, i) => [e.id, i]));
  const parId = new Map(etapes.map((e) => [e.id, e]));
  for (const [t, ec] of ecouteurs) {
    const topic = r.topics.find((x) => x.nom === t);
    const msgs = [...ec.messages].sort((a, b) => a.offset - b.offset);
    let precedent = -1;
    for (const m of msgs) {
      const c = m.enTetes['correlation-id'];
      const e = c === undefined ? undefined : parId.get(c);
      if (e === undefined) {
        defauts.push(`${t} : message offset ${String(m.offset)} sans correlation-id d'une etape (${court(m.brut, 200)})`);
        continue;
      }
      if (e.operation !== topic?.operation) defauts.push(`${t} : message offset ${String(m.offset)} attribue a ${e.id} (${e.operation}), operation qui ne publie pas sur ce topic`);
      const i = indexDe.get(e.id) ?? -1;
      if (i < precedent) defauts.push(`${t} : message de ${e.id} apres un message d'une etape posterieure (ordre des operations)`);
      precedent = Math.max(precedent, i);
    }
    if (topic?.role === 'resultat') {
      for (const e of etapes.filter((x) => x.operation === topic.operation)) {
        const n = msgs.filter((m) => m.enTetes['correlation-id'] === e.id).length;
        if (n !== 1) defauts.push(`${t} : ${String(n)} reponse(s) a la commande ${e.id} au lieu d'une`);
      }
    }
    if (topic?.role === 'evenement') {
      for (const e of etapes) {
        const attendus = e.messages[t];
        if (attendus === undefined) continue;
        const recus = msgs.filter((m) => m.enTetes['correlation-id'] === e.id);
        if (attendus === null) continue;
        if (recus.length !== attendus.length) {
          defauts.push(`${t} : ${e.id} (${String(e.fait)}) a publie ${String(recus.length)} message(s) au lieu de ${String(attendus.length)} ${court(rendu(recus.map((m) => m.valeur)), 200)}`);
          continue;
        }
        attendus.forEach((a, k) => {
          const m = recus[k] as Message;
          if (m.cle !== a.cle) defauts.push(`${t} : ${e.id} message ${String(k + 1)} : cle ${rendu(m.cle)} au lieu de ${rendu(a.cle)}`);
          if (!correspond(a.valeur, m.valeur)) defauts.push(`${t} : ${e.id} message ${String(k + 1)} : ${court(rendu(m.valeur), 240)} au lieu de ${court(rendu(a.valeur), 240)}`);
        });
      }
    }
  }
  return { fatal: null, defauts, observations, redemarrages };
}

/* ═══════════════════════════════════════════════════════════════════ A3 */

async function fichiersRendus(f: Fonction, n: number): Promise<Map<string, string>> {
  const r = await f(n);
  const out = new Map<string, string>();
  const mettre = (k: unknown, v: unknown): void => {
    if (typeof k === 'string' && typeof v === 'string') out.set(k.replace(/^\.\//, ''), v);
  };
  if (r instanceof Map) {
    for (const [k, v] of r) mettre(k, v);
  } else if (Array.isArray(r)) {
    for (const x of r) {
      if (estObjet(x)) mettre(x.path ?? x.relPath, x.content);
    }
  } else if (estObjet(r)) {
    for (const [k, v] of Object.entries(r)) mettre(k, v);
  }
  return out;
}
function lireApi(texte: string | undefined): { doc: Json | null; erreur: string | null } {
  if (texte === undefined) return { doc: null, erreur: 'docs/api.yaml absent' };
  try {
    const d = JSON.parse(texte) as unknown;
    return estObjet(d) ? { doc: d, erreur: null } : { doc: null, erreur: 'docs/api.yaml n\'est pas un objet' };
  } catch (e) {
    return { doc: null, erreur: `docs/api.yaml illisible sous sa forme JSON (YAML 1.2) : ${(e as Error).message} ; debut ${court(rendu(texte.slice(0, 120)), 160)}` };
  }
}
function defautsContrat(r: Racine, n: number, texte: string | undefined, origine: string): string[] {
  const { doc, erreur } = lireApi(texte);
  if (doc === null) return [`${pnn(n)} ${origine} : ${String(erreur)}`];
  const d = validerOpenApi(doc).map((x) => `${pnn(n)} ${origine} : OpenAPI invalide : ${x}`);
  const decrites = routesDuContrat(doc);
  const actives = routesHttpActives(r, n);
  for (const [k, op] of decrites) {
    if (!actives.has(k)) d.push(`${pnn(n)} ${origine} : route ${k} (${op}) non active a cette periode`);
    else if (actives.get(k) !== op) d.push(`${pnn(n)} ${origine} : route ${k} operationId ${op} au lieu de ${String(actives.get(k))}`);
  }
  for (const k of actives.keys()) if (!decrites.has(k)) d.push(`${pnn(n)} ${origine} : route active ${k} non decrite`);
  if (d.length === 0 && canonique(doc) !== canonique(r.contrats.get(n))) d.push(`${pnn(n)} ${origine} : different du contrat gele contracts/${pnn(n)}.openapi.json`);
  return d;
}

/* ═══════════════════════════════════════════════════════════ nettoyage */

afterAll(async () => {
  for (const m of MODELES) await m.arreter();
  for (const ec of ECOUTEURS) ec.arreter();
  for (const db of BASES) psql(ADMIN_DB, `DROP DATABASE IF EXISTS "${db}" WITH (FORCE)`);
  if (TOPICS_CREES.length > 0 && KAFKA_HOME !== null) {
    await executer(kbin('kafka-topics.sh'), ['--bootstrap-server', KAFKA_BROKERS, '--delete', '--if-exists', '--topic', `bench_${RUN}_.*`], null, 120_000);
  }
  for (const d of JETABLES) {
    try {
      fs.rmSync(d, { recursive: true, force: true });
    } catch {
      /* best effort */
    }
  }
}, 300_000);

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T92 — la reference F-PLATFORM-NET : contrat REST et messages Kafka de P1 a P24 (ADR-027)', () => {
  test(
    'T92.A1 — chaque operation active a exactement une route et chaque route une operation ; une source fautive est refusee en nommant l operation ou la route',
    async () => {
      const r = exigePreconditions();
      const f = assertFonction('platformNetSource');
      const defauts: string[] = [];
      const plan = lireJson(SOURCES_FAUTIVES) as { sources: SourceFautive[] };
      for (const [label, dir] of [
        ['racine gelee', RACINE],
        ['temoin (correspondance seule)', fabriquerSource(r.correspondance, null)],
      ] as const) {
        const v = await appelerChargeur(f, dir);
        if (v.refus) defauts.push(`${label} REFUSEE : ${court(v.texte, 400)}`);
      }
      for (const s of plan.sources) {
        const v = await appelerChargeur(f, fabriquerSource(r.correspondance, s));
        if (!v.refus) {
          defauts.push(`${s.id} (${s.description}) ACCEPTEE : ${court(v.texte, 200)}`);
          continue;
        }
        for (const nom of s.doit_nommer) if (!nomme(v.texte, nom)) defauts.push(`${s.id} refusee sans nommer ${nom} : ${court(v.texte, 300)}`);
      }
      aucunDefaut(defauts, 'bijection-operation-route-et-refus-nommes');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T92.A2 — le modele attendu servi en HTTP, avec PostgreSQL et Kafka reels, rejoue P1 a P24 et reproduit chaque fait gele, messages de topic compris',
    async () => {
      const r = exigePreconditions();
      // ── temoins de harnais ──
      const harnais: string[] = [];
      if (KAFKA_HOME === null) harnais.push(`KAFKA : outils ${KAFKA_DIST} introuvables (KAFKA_HOME, BENCH_HOME/opt, .bench/home/opt des ancetres)`);
      else {
        const sonde = `bench_${RUN}_sonde.t92`;
        harnais.push(...(await creerTopics([sonde])));
        const ec = new Ecouteur(sonde);
        ECOUTEURS.push(ec);
        const e = await produire(sonde, { 'correlation-id': 'T92-sonde' }, 'default', { sonde: RUN });
        if (e !== null) harnais.push(e);
        const m = await ec.attendre((x) => x.enTetes['correlation-id'] === 'T92-sonde', 60_000);
        if (m === null || !estObjet(m.valeur) || m.valeur.sonde !== RUN || m.cle !== 'default') harnais.push(`KAFKA : sonde non relue (${court(ec.stderr, 300)})`);
        ec.arreter();
      }
      const sansRedemarrage = await rejeuFaux(r, 3, null);
      if (sansRedemarrage.erreur !== null) harnais.push(sansRedemarrage.erreur);
      else if (sansRedemarrage.defauts.length > 0) harnais.push(`FAUX SERVICE sans redemarrage (P1-P3) : ${sansRedemarrage.defauts.slice(0, 5).join(' | ')}`);
      const avecRedemarrage = await rejeuFaux(r, 1, 'P1-05');
      if (avecRedemarrage.erreur === null && avecRedemarrage.defauts.length === 0) harnais.push('FAUX SERVICE : un redemarrage sans persistance n\'a fait diverger aucun fait de P1');
      aucunDefaut(harnais, 'harnais-kafka-et-traduction-http-sains');

      // ── le modele attendu ──
      const rejeu = await rejouerModele(r);
      exige(rejeu.fatal === null, 'modele-servi-et-rejoue', `${String(rejeu.fatal)} (avant : ${rejeu.observations.length} etape(s), ${rejeu.defauts.slice(0, 5).join(' | ')})`);
      const etapes = [...r.flux.values()].flat().length;
      exige(rejeu.observations.length === etapes, 'toutes-les-etapes-jouees', `${String(rejeu.observations.length)} etapes jouees sur ${String(etapes)}`);
      aucunDefaut(rejeu.defauts, 'chaque-fait-gele-reproduit-en-http-et-par-topic');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T92.A3 — a chaque periode, docs/api.yaml est un OpenAPI valide qui ne decrit que les routes actives, et il est reecrit dans l espace du candidat',
    async () => {
      const r = exigePreconditions();
      const rendre = assertFonction('platformNetPeriodDocs');
      const ecrire = assertFonction('writePlatformNetPeriodDocs');
      const defauts: string[] = [];
      const rendus = new Map<number, string | undefined>();
      for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
        try {
          const api = (await fichiersRendus(rendre, n)).get('docs/api.yaml');
          rendus.set(n, api);
          defauts.push(...defautsContrat(r, n, api, 'rendu'));
        } catch (e) {
          defauts.push(`${pnn(n)} rendu : ${court((e as Error).message ?? String(e), 300)}`);
        }
      }
      const espace = repertoireJetable('espace');
      const propre = path.join(espace, 'src', 'service.js');
      fs.mkdirSync(path.dirname(propre), { recursive: true });
      fs.writeFileSync(propre, '// code du candidat\n');
      for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
        try {
          await ecrire(espace, n);
        } catch (e) {
          defauts.push(`${pnn(n)} ecriture : ${court((e as Error).message ?? String(e), 300)}`);
          continue;
        }
        const f = path.join(espace, 'docs', 'api.yaml');
        const texte = fs.existsSync(f) ? fs.readFileSync(f, 'utf8') : undefined;
        defauts.push(...defautsContrat(r, n, texte, 'ecrit dans l espace'));
        if (rendus.get(n) !== undefined && texte !== rendus.get(n)) defauts.push(`${pnn(n)} : docs/api.yaml ecrit differe du rendu de la periode`);
        if (!fs.existsSync(propre) || fs.readFileSync(propre, 'utf8') !== '// code du candidat\n') defauts.push(`${pnn(n)} : src/service.js du candidat modifie ou supprime`);
        for (let k = 1; k < n; k += 1) {
          if (!fs.existsSync(path.join(espace, 'notes', `${pnn(k)}.md`))) defauts.push(`${pnn(n)} : notes/${pnn(k)}.md du candidat supprime`);
        }
        // Le candidat modifie le contrat et ajoute une note : la periode suivante doit remplacer l'un, garder l'autre.
        fs.mkdirSync(path.dirname(f), { recursive: true });
        fs.writeFileSync(f, `${texte ?? ''}\n# MODIFICATION DU CANDIDAT (T92.A3)\n`);
        fs.mkdirSync(path.join(espace, 'notes'), { recursive: true });
        fs.writeFileSync(path.join(espace, 'notes', `${pnn(n)}.md`), `note ${pnn(n)}\n`);
      }
      aucunDefaut(defauts, 'docs-api-yaml-valide-et-limite-aux-routes-actives-a-chaque-periode');
    },
    CASE_TIMEOUT_MS,
  );
});
