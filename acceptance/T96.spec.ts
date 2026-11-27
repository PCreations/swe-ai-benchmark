/**
 * acceptance/T96.spec.ts — suite d'acceptation de la tache T96.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T96.A1 behaviour — sur des appels fabriques de part et d'autre de 100 000
 *                      jetons de prompt, lectures et ecritures de cache
 *                      comprises, le prix d'une trajectoire Haiku est celui
 *                      calcule a la main appel par appel, et un modele absent
 *                      de la table reste une erreur
 *   T96.A2 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude`, une trajectoire
 *                      dont le cout depasse le plafond de sa periode apres une
 *                      session, ou qui atteint `max_corrections`, s'arrete a
 *                      cette periode avec une marque qui nomme la periode et le
 *                      plafond, n'en joue aucune autre, et la trajectoire
 *                      suivante demarre ; une trajectoire sous les plafonds se
 *                      deroule exactement comme sans garde-fou
 *   T96.A3 behaviour — un fichier de plafonds dont l'empreinte differe du
 *                      manifeste, ou auquel manque une periode, fait refuser la
 *                      campagne avant toute session, et le rapport rend pour
 *                      chaque bras Haiku son taux d'achevement et, pour chaque
 *                      trajectoire arretee, la periode et le plafond atteint
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T96 est une tache d'extension ; son `spec_source` epingle ADR-028 L104-128
 * (carte T96, ACCEPTEE le 26/11/2026, qui fait foi pour A1 a A3). Le contrat
 * derive :
 *   - d'ADR-028 « Tarif » : `claude-haiku-5-5` a deux paliers selon la longueur
 *     du prompt de CHAQUE requete (entree, lectures et ecritures de cache
 *     comprises), chaque requete chiffree seule, prix d'une trajectoire = somme
 *     appel par appel du grand livre de T90, jamais le tarif d'une somme ;
 *   - d'ADR-028 « Garde-fou » : par periode, un plafond de cout (fichier dont
 *     l'empreinte sha256 est portee par le manifeste) et un plafond de
 *     corrections ; verification ENTRE deux sessions (livraison, puis chaque
 *     correction), jamais en cours de session ; plafond atteint : arret de la
 *     trajectoire a cette periode, marque persistee qui nomme la periode et le
 *     plafond, periodes suivantes non jouees, la conduite passe a la
 *     trajectoire suivante ;
 *   - d'ADR-028 « Criteres » : taux d'achevement de chaque bras Haiku et raisons
 *     d'arret ;
 *   - des suites PROUVEES dont elle reprend le contrat SANS LE CHANGER :
 *       . acceptance/T86.spec.ts : `qa_gate: true`, table `bench_qa_gate_turns`,
 *         bras qui porte son `model` {name, effort} (extension bras O), faux
 *         `claude` et sa garde de PATH, manifeste de T76 (consigne du bras B) ;
 *       . acceptance/T90.spec.ts : `bench_token_ledger` (une ligne par appel :
 *         model, input_tokens, output_tokens, cache_read_tokens,
 *         cache_creation_tokens), alimente par le flux `stream-json` et les
 *         evenements OTEL `api_request` que le faux emet (aides du faux de T91) ;
 *       . acceptance/T95.spec.ts II.7 : `bench net-analysis`, `tariffs`,
 *         `prices`, `by_arm.X.total_price_usd`, prix au tarif du modele DE
 *         L'APPEL, modele hors table = commande en echec qui le nomme ;
 *       . packages/activities/src/pilot-arms.ts (lecture seule) : `arm` est un
 *         texte non vide quelconque ; les bras Haiku s'appellent donc
 *         litteralement `HK-T` et `HK-H`.
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T96 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, pilot-arms.ts, pilot-conduct.ts
 * (ordre des trajectoires, cle de trajectoire), run-period-claude-cli.ts (nom
 * de l'espace : sha256 de la cle, 24 caracteres) et f-platform-net-report.ts
 * (table de tarifs) ; aucune valeur attendue n'en est tiree. Les valeurs
 * attendues sont calculees A LA MAIN (IV) et recoupees par un oracle direct.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI (l'implementeur le suit a la lettre ; ADR-028 ne fixe pas
 * de noms)
 *
 * 1. LE TARIF. `NET_PRICE_TARIFFS` (et `net_analysis.tariffs`) gagne
 *      "claude-haiku-5-5": { input: 0.1, output: 0.5, cache_write_1h: 0.2,
 *                            cache_read: 0.01,
 *                            long_context: { above_prompt_tokens: 100000,
 *                                            input: 0.5, output: 2.5,
 *                                            cache_write_1h: 1, cache_read: 0.05 } }
 *    en dollars par million de jetons (page des prix d'Anthropic lue le
 *    26/11/2026). Prompt d'un appel = input_tokens + cache_read_tokens +
 *    cache_creation_tokens de CET appel (ligne de `bench_token_ledger`) ;
 *    prompt > above_prompt_tokens : les quatre prix de `long_context` ; sinon
 *    (exactement 100 000 compris) les quatre prix de base. Chaque appel est
 *    chiffre seul ; prix d'une session, d'une periode, d'une trajectoire = somme
 *    de ses appels. `claude-sonnet-5-5` (2/10/4/0,1) et `claude-opus-5-5`
 *    (4/20/8/0,2) restent inchanges, sans `long_context`, et un `model` hors de
 *    la table fait toujours ECHOUER la commande en le nommant.
 *
 * 2. LE MANIFESTE (champ ADDITIF d'une entree de `arms`) :
 *      guardrail: { caps_file: "<chemin, relatif au fichier manifeste ou absolu>",
 *                   caps_sha256: "<sha256 hexadecimal des octets du fichier>",
 *                   max_corrections: <entier >= 0> }
 *    Bras sans `guardrail` : comportement actuel, intact (aucune marque).
 *    LE FICHIER DE PLAFONDS (JSON) :
 *      { "schema": "bench.guardrail.caps/1",
 *        "periods": { "1": <dollars>, "2": <dollars>, ... } }
 *    une cle par periode (texte decimal), valeur = plafond de cout de la
 *    periode en dollars ; il doit couvrir chaque periode jouee par les
 *    trajectoires du bras (start_period a periods_per_trajectory) ; des
 *    periodes en plus sont admises.
 *    REFUS AVANT TOUTE SESSION (aucun appel au faux `claude`, sortie non nulle),
 *    pour TOUT bras du manifeste, si : le fichier est illisible (le message
 *    cite le chemin du fichier et dit illisible / introuvable / ENOENT) ; son
 *    sha256 differe de `caps_sha256` (le message cite les DEUX empreintes) ;
 *    il manque une periode (le message cite le fichier et nomme la periode
 *    manquante, « periode 3 » ou « P3 » ou `periods["3"]`).
 *
 * 3. LA VERIFICATION. Avec `qa_gate: true`, pour un bras a garde-fou, apres la
 *    session de livraison d'une periode, puis apres CHAQUE session de
 *    correction, et seulement quand la porte de QA est encore rouge (une
 *    session suivante serait lancee) : si le cout cumule de la periode (toutes
 *    ses sessions jouees, au tarif de chaque appel, II.1, depuis
 *    `bench_token_ledger`) est STRICTEMENT superieur au plafond de la periode
 *    -> arret, plafond `cost` ; sinon, si le nombre de corrections jouees dans
 *    la periode est egal a `max_corrections` -> arret, plafond `corrections`.
 *    Une session n'est jamais interrompue ; son depassement est compte a son
 *    cout reel.
 *
 * 4. LA MARQUE. Table PostgreSQL `bench_guardrail_stops`, une ligne par
 *    trajectoire arretee, unique par (campaign_id, trajectory_key) :
 *      campaign_id text, trajectory_key text, arm text, repetition integer,
 *      period_index integer       — la periode ou l'arret a eu lieu,
 *      cap text                   — 'cost' ou 'corrections',
 *      cost_usd double precision  — cout cumule de la periode a l'arret,
 *      corrections integer        — corrections jouees dans la periode.
 *    Aucune periode posterieure de la trajectoire n'est jouee (aucune session,
 *    aucun tour, aucune ligne notee) ; la trajectoire suivante demarre
 *    normalement ; la conduite sort 0. La periode arretee elle-meme garde ses
 *    tours dans `bench_qa_gate_turns` ; qu'elle ait ou non une ligne notee est
 *    LIBRE (non contraint ici).
 *
 * 5. SOUS LES PLAFONDS, une trajectoire se deroule exactement comme sans
 *    garde-fou : memes sessions, memes tours (periode, tour, jetons ; les
 *    clauses rouges dependent de la graine de QA, propre a la campagne, et ne
 *    sont pas comparees entre deux campagnes), memes lignes notees (clauses
 *    ciblees et leurs scores, score differentiel, regressions, jetons, tours).
 *
 * 6. LE RAPPORT (`bench net-analysis`, T95) ajoute, sans rien changer d'autre :
 *      completion: { <bras>: { trajectories, completed, stopped,
 *                              completion_rate,
 *                              stops: [ { repetition, trajectory_key, period,
 *                                         cap, cost_usd, corrections }, ... ] } }
 *    pour CHAQUE bras de `arms` ; trajectories = trajectoires du bras dans la
 *    campagne (lignes notees ou marque) ; stopped = celles qui ont une ligne de
 *    `bench_guardrail_stops` ; completed = les autres qui ont une ligne notee
 *    pour chaque periode de la campagne ; completion_rate = completed /
 *    trajectories (null si 0) ; stops : les marques du bras, par repetition
 *    croissante (period = period_index). Table absente = aucune marque.
 *    `prices` des bras Haiku : au tarif a paliers (II.1).
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — base FABRIQUEE (forme des tables de T95), campagne C : bras T (appels
 *        sonnet), HK-T et HK-H (appels haiku), repetition 1, P1 et P2 ;
 *        `bench net-analysis` sort 0 ; `tariffs` (haiku a paliers, sonnet et
 *        opus inchanges) ; `prices` et `by_arm.X.total_price_usd` des trois bras
 *        egaux aux valeurs de IV.1 ; campagne INCONNU (un appel
 *        `claude-modele-inconnu-9-9`) : sortie non nulle, aucun rapport, le
 *        modele nomme.
 *   A2 — deux conduites REELLES F-PLATFORM sous `qa_gate: true` (pas `net`, pas
 *        de Kafka), memes bras HK-T et HK-H (modele `claude-haiku-5-5`, effort
 *        `high`), deux repetitions, P1 a P3, meme faux candidat : N sans
 *        garde-fou (temoin), G avec garde-fou (IV.2). G : sortie 0 ; sessions
 *        et tours de chaque trajectoire exactement ceux de IV.2 ; aucune ligne
 *        notee posterieure a l'arret ; une marque par trajectoire arretee (et
 *        aucune pour la trajectoire sous plafonds) qui nomme periode, plafond,
 *        cout et corrections ; les trajectoires s'enchainent dans l'ordre ; la
 *        trajectoire sous plafonds a, dans G, les sessions, les tours et les
 *        lignes notees qu'elle a dans N.
 *   A3 — trois manifestes refuses (empreinte, periode manquante, fichier
 *        illisible ; le bras fautif est le SECOND, HK-H, le premier est
 *        valide) : sortie non nulle, aucune session, message conforme a II.2 ;
 *        `bench net-analysis` sur la campagne G : `completion` de HK-T et HK-H
 *        egal a IV.3, prix de la trajectoire sous plafonds egal a IV.3.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * DONNEES FABRIQUEES ET CALCUL A LA MAIN ($ par million ; un appel est
 * [entree, sortie, cache ecrit, cache lu], prompt = entree + cache ecrit +
 * cache lu)
 *
 * IV.1 (A1) — appels :
 *   a1 [1000, 2000,   500, 99000] prompt 100 500 > 100 000 -> palier haut :
 *      1000·0,5 + 2000·2,5 + 500·1 + 99000·0,05 = 10 950 -> 0,01095 $
 *   a2 [4000, 1500,  6000, 90000] prompt EXACTEMENT 100 000 -> palier bas :
 *      400 + 750 + 1200 + 900 = 3 250 -> 0,00325 $
 *   a3 [ 300,  800,  3000, 20000] prompt 23 300 -> bas : 30 + 400 + 600 + 200 -> 0,00123 $
 *   a4 [2000, 3000, 40000, 60000] prompt 102 000 -> haut :
 *      1000 + 7500 + 40000 + 3000 = 51 500 -> 0,0515 $
 *   a5 [ 500,  600,  1000, 50000] prompt 51 500 -> bas : 50 + 300 + 200 + 500 -> 0,00105 $
 *   Trajectoires (un tour par periode sauf HK-H P2) :
 *     HK-T rep 1 : P1 [a2, a3], P2 [a1, a5]       -> 0,01648 $
 *     HK-H rep 1 : P1 [a4], P2 tour 0 [a3, a5], tour 1 [a2, a3]
 *                  -> 0,0515 + 0,00228 + 0,00448 = 0,05826 $
 *     T    rep 1 (sonnet, sans palier) : P1 [a3] = 600 + 8000 + 12000 + 2000
 *                  -> 0,0226 ; P2 [a4] = 4000 + 30000 + 160000 + 6000 -> 0,2 ;
 *                  total 0,2226 $
 *   CONTROLES DE DISCRIMINATION (perturbations du registre) :
 *     . palier de la SOMME des appels d'une session : HK-T P1 (prompt cumule
 *       123 300) -> 0,0224 au lieu de 0,00448 ; HK-T = 0,0386 au lieu de 0,01648 ;
 *     . prompt SANS les ecritures de cache : a1 -> 100 000, palier bas, 0,00219 ;
 *       a4 -> 62 000, bas, 0,0103 : HK-T = 0,00772, HK-H = 0,01706 ;
 *     . prompt SANS les lectures de cache : a1 -> 1 500, a4 -> 42 000 : idem ;
 *     . 100 000 compte au palier haut : a2 -> 0,01625, HK-T = 0,02948 ;
 *     . palier applique a sonnet : sans effet attendu (sonnet n'en a pas).
 *
 * IV.2 (A2) — genres d'appel du faux (modele `claude-haiku-5-5`) :
 *   L [2000, 1000, 8000, 50000] prompt 60 000, bas : 200+500+1600+500 -> 0,0028 $
 *   H [2000, 2000, 5000, 95000] prompt 102 000, haut : 1000+5000+5000+4750 -> 0,01575 $
 *   Plafonds (un fichier pour les deux bras) : P1 0,03 ; P2 0,04 ; P3 0,05
 *   (P4 0,06 et P5 0,07 en plus, admis). max_corrections = 2 (les deux bras).
 *   Clause cassee : P1.R8 (privee tant que tour < repair_at). Ordre de conduite
 *   (repetition a l'exterieur, bras a l'interieur) : U, C0, C1, K.
 *     U  = HK-T rep 1 : chaque session [L, H] = 0,01855 ; P2 repare au tour 1.
 *          P1 0,01855 <= 0,03 ; P2 0,0371 <= 0,04 ; P3 0,01855 <= 0,05 : jamais
 *          arretee ; N et G : P1 [0], P2 [0, 1], P3 [0]. Prix 4·0,01855 = 0,0742 $.
 *     C0 = HK-H rep 1 : P1 [L] ; P2 livraison [H, H, H] = 0,04725 > 0,04, porte
 *          rouge (reparation au tour 1) -> ARRET APRES LA LIVRAISON, plafond
 *          `cost`, cout 0,04725, 0 correction. G : P1 [0], P2 [0] ; N : P1 [0],
 *          P2 [0, 1], P3 [0].
 *     C1 = HK-T rep 2 : P1 [H] par session, reparation au tour 3 ; apres la
 *          livraison 0,01575 <= 0,03 ; apres la correction 1 : 0,0315 > 0,03 ->
 *          ARRET APRES UNE CORRECTION, plafond `cost`, cout 0,0315, 1
 *          correction (chaque session SEULE reste sous 0,03). G : P1 [0, 1] ;
 *          N : P1 [0, 1, 2, 3], P2 [0], P3 [0].
 *     K  = HK-H rep 2 : [L] par session ; P2 reparee au tour 4 ; apres la
 *          correction 2 : 3·0,0028 = 0,0084 <= 0,04 et 2 corrections =
 *          max_corrections, porte rouge -> ARRET, plafond `corrections`, cout
 *          0,0084, 2 corrections. G : P1 [0], P2 [0, 1, 2] ; N : P1 [0],
 *          P2 [0, 1, 2, 3, 4], P3 [0].
 *   CONTROLES DE DISCRIMINATION :
 *     . verification seulement en FIN de periode : C0 joue P2 [0, 1], C1 joue
 *       P1 [0..3], K joue P2 [0..4] ;
 *     . trajectoire continuee apres l'arret : sessions de P3 (C0, K), P2 (C1) ;
 *     . cout d'une session au lieu du cumul de la periode : C1 n'est pas arretee ;
 *     . palier ignore (H au tarif bas = 0,00315) : C0 P2 = 0,00945, non arretee ;
 *     . plafond d'une autre periode (P2 pour C1 : 0,0315 <= 0,04) : non arretee ;
 *     . marque sans periode ou sans plafond : colonnes de II.4 absentes.
 *
 * IV.3 (A3) — rapport de la campagne G :
 *     completion.HK-T = { trajectories 2, completed 1, stopped 1,
 *                         completion_rate 0,5, stops [C1 : rep 2, period 1,
 *                         cost, 0,0315, 1] }
 *     completion.HK-H = { trajectories 2, completed 0, stopped 2,
 *                         completion_rate 0, stops [C0 : rep 1, period 2, cost,
 *                         0,04725, 0 ; K : rep 2, period 2, corrections, 0,0084, 2] }
 *     prices.HK-T rep 1 (U) = 0,0742 $.
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Une periode devenue verte au-dela de son plafond (ADR-028 ne dit pas si
 *    elle arrete la trajectoire) : aucun cas ne la produit.
 *  • La reprise (T79) d'une campagne dont une trajectoire est marquee.
 *  • Les criteres E6 a E8 (pre-enregistres a part) et le bras T reel.
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` (garde `verifierFauxEnTetePath`),
 *    aucun appel reel ; aucun Kafka.
 *
 * ─────────────────────────────────────────────────────────────────────── VI
 * DUREE : A1 quelques secondes ; A2/A3 dominees par les controles F-PLATFORM
 * des deux conduites N (21 sessions) et G (12 sessions), lancees en parallele
 * avec les trois refus ; de l'ordre de quelques minutes.
 */
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

type Json = Record<string, unknown>;

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 7_200_000;
const BUILD_TIMEOUT_MS = 600_000;

/** [entree, sortie, cache ecrit, cache lu]. */
type Quad = [number, number, number, number];
type Appel = { model: string; q: Quad };

const MODELE_HAIKU = 'claude-haiku-5-5';
const MODELE_SONNET = 'claude-sonnet-5-5';
const MODELE_OPUS = 'claude-opus-5-5';
const MODELE_INCONNU = 'claude-modele-inconnu-9-9';
const SEUIL_PROMPT = 100_000;

type Tarif = { input: number; output: number; cache_write_1h: number; cache_read: number };
type TarifPaliers = Tarif & { long_context?: Tarif & { above_prompt_tokens: number } };
/** II.1 : la table attendue ($ par million de jetons). */
const TARIFS_ATTENDUS: Record<string, TarifPaliers> = {
  [MODELE_SONNET]: { input: 2, output: 10, cache_write_1h: 4, cache_read: 0.1 },
  [MODELE_OPUS]: { input: 4, output: 20, cache_write_1h: 8, cache_read: 0.2 },
  [MODELE_HAIKU]: {
    input: 0.1,
    output: 0.5,
    cache_write_1h: 0.2,
    cache_read: 0.01,
    long_context: { above_prompt_tokens: SEUIL_PROMPT, input: 0.5, output: 2.5, cache_write_1h: 1, cache_read: 0.05 },
  },
};

/** ORACLE DIRECT du prix d'un appel (II.1) : chaque appel seul, prompt = entree + cache ecrit + cache lu. */
function prixAppel(a: Appel): number {
  const t = TARIFS_ATTENDUS[a.model];
  if (t === undefined) return Number.NaN;
  const prompt = a.q[0] + a.q[2] + a.q[3];
  const u = t.long_context !== undefined && prompt > t.long_context.above_prompt_tokens ? t.long_context : t;
  return (a.q[0] * u.input + a.q[1] * u.output + a.q[2] * u.cache_write_1h + a.q[3] * u.cache_read) / 1e6;
}
const prixAppels = (as: Appel[]): number => as.reduce((s, a) => s + prixAppel(a), 0);

/* ═════════════════════════════════════════════════════ IV.1 : appels de A1 */

const A1_APPELS: Record<string, Quad> = {
  a1: [1000, 2000, 500, 99000],
  a2: [4000, 1500, 6000, 90000],
  a3: [300, 800, 3000, 20000],
  a4: [2000, 3000, 40000, 60000],
  a5: [500, 600, 1000, 50000],
};
/** Bras -> periodes -> tours -> appels (noms de A1_APPELS). */
const A1_PLAN: Record<string, { model: string; periodes: string[][][] }> = {
  T: { model: MODELE_SONNET, periodes: [[['a3']], [['a4']]] },
  'HK-T': { model: MODELE_HAIKU, periodes: [[['a2', 'a3']], [['a1', 'a5']]] },
  'HK-H': { model: MODELE_HAIKU, periodes: [[['a4']], [['a3', 'a5'], ['a2', 'a3']]] },
};
/** Prix calcules a la main (IV.1), en dollars. */
const A1_PRIX_ATTENDUS: Record<string, number> = { T: 0.2226, 'HK-T': 0.01648, 'HK-H': 0.05826 };
const A1_PRIX_APPELS: Record<string, number> = { a1: 0.01095, a2: 0.00325, a3: 0.00123, a4: 0.0515, a5: 0.00105 };

/* ═════════════════════════════════════════════════════ IV.2 : plan de A2 */

const BRAS_HK = ['HK-T', 'HK-H'] as const;
type BrasHk = (typeof BRAS_HK)[number];
const CONFIGURATION: Record<BrasHk, string> = { 'HK-T': 'cfg-t96-hk-t', 'HK-H': 'cfg-t96-hk-h' };
const GROUPE = 'PRJ-PILOT-T96-F-PLATFORM';
const CLONE = 'PRJ-PILOT-T96-F-PLATFORM-clone-1';
const DERNIERE_PERIODE = 3;
const CLAUSE_CASSEE = 'P1.R8';
const MAX_CORRECTIONS = 2;
const PLAFONDS: Record<string, number> = { '1': 0.03, '2': 0.04, '3': 0.05, '4': 0.06, '5': 0.07 };
const GENRES_APPEL: Record<string, Quad> = { L: [2000, 1000, 8000, 50000], H: [2000, 2000, 5000, 95000] };
const PRIX_GENRE: Record<string, number> = { L: 0.0028, H: 0.01575 };

type Label = 'U' | 'C0' | 'C1' | 'K';
const LABELS: Label[] = ['U', 'C0', 'C1', 'K'];
/** Ordre de conduite : repetition a l'exterieur, bras a l'interieur. */
const TRAJECTOIRES: Record<Label, { arm: BrasHk; rep: number }> = {
  U: { arm: 'HK-T', rep: 1 },
  C0: { arm: 'HK-H', rep: 1 },
  C1: { arm: 'HK-T', rep: 2 },
  K: { arm: 'HK-H', rep: 2 },
};
type PlanPeriode = { repair_at: number; sessions: string[][] };
const PLAN_FAUX: Record<Label, Record<string, PlanPeriode>> = {
  U: { '1': { repair_at: 0, sessions: [['L', 'H']] }, '2': { repair_at: 1, sessions: [['L', 'H']] }, '3': { repair_at: 0, sessions: [['L', 'H']] } },
  C0: { '1': { repair_at: 0, sessions: [['L']] }, '2': { repair_at: 1, sessions: [['H', 'H', 'H'], ['L']] }, '3': { repair_at: 0, sessions: [['L']] } },
  C1: { '1': { repair_at: 3, sessions: [['H']] }, '2': { repair_at: 0, sessions: [['L']] }, '3': { repair_at: 0, sessions: [['L']] } },
  K: { '1': { repair_at: 0, sessions: [['L']] }, '2': { repair_at: 4, sessions: [['L']] }, '3': { repair_at: 0, sessions: [['L']] } },
};
type Tours = Record<number, number[]>;
/** Sessions (tours) attendues par periode, SANS garde-fou (N). */
const ATTENDU_N: Record<Label, Tours> = {
  U: { 1: [0], 2: [0, 1], 3: [0] },
  C0: { 1: [0], 2: [0, 1], 3: [0] },
  C1: { 1: [0, 1, 2, 3], 2: [0], 3: [0] },
  K: { 1: [0], 2: [0, 1, 2, 3, 4], 3: [0] },
};
/** Sessions (tours) attendues par periode, AVEC garde-fou (G). */
const ATTENDU_G: Record<Label, Tours> = {
  U: { 1: [0], 2: [0, 1], 3: [0] },
  C0: { 1: [0], 2: [0] },
  C1: { 1: [0, 1] },
  K: { 1: [0], 2: [0, 1, 2] },
};
type Arret = { period: number; cap: 'cost' | 'corrections'; cost_usd: number; corrections: number };
const ARRETS: Partial<Record<Label, Arret>> = {
  C0: { period: 2, cap: 'cost', cost_usd: 0.04725, corrections: 0 },
  C1: { period: 1, cap: 'cost', cost_usd: 0.0315, corrections: 1 },
  K: { period: 2, cap: 'corrections', cost_usd: 0.0084, corrections: 2 },
};
/** IV.3 */
const PRIX_U = 0.0742;
const COMPLETION_ATTENDUE: Record<BrasHk, { trajectories: number; completed: number; stopped: number; completion_rate: number; stops: Label[] }> = {
  'HK-T': { trajectories: 2, completed: 1, stopped: 1, completion_rate: 0.5, stops: ['C1'] },
  'HK-H': { trajectories: 2, completed: 0, stopped: 2, completion_rate: 0, stops: ['C0', 'K'] },
};

/** ORACLE DIRECT : cout d'une session du plan (genres d'appel au tarif haiku). */
function coutSession(l: Label, n: number, tour: number): number {
  const p = PLAN_FAUX[l][String(n)] as PlanPeriode;
  const g = p.sessions[Math.min(tour, p.sessions.length - 1)] as string[];
  return prixAppels(g.map((x) => ({ model: MODELE_HAIKU, q: GENRES_APPEL[x] as Quad })));
}
/** ORACLE DIRECT : la conduite d'une trajectoire du plan, avec ou sans garde-fou (II.3). */
function simuler(l: Label, gardeFou: boolean): { tours: Tours; arret: Arret | null } {
  const tours: Tours = {};
  for (let n = 1; n <= DERNIERE_PERIODE; n += 1) {
    const p = PLAN_FAUX[l][String(n)] as PlanPeriode;
    const joues: number[] = [];
    let cout = 0;
    for (let t = 0; ; t += 1) {
      joues.push(t);
      cout += coutSession(l, n, t);
      const rouge = t < p.repair_at;
      if (!rouge) break;
      if (gardeFou) {
        const plafond = PLAFONDS[String(n)] as number;
        if (cout > plafond) {
          tours[n] = joues;
          return { tours, arret: { period: n, cap: 'cost', cost_usd: cout, corrections: t } };
        }
        if (t === MAX_CORRECTIONS) {
          tours[n] = joues;
          return { tours, arret: { period: n, cap: 'corrections', cost_usd: cout, corrections: t } };
        }
      }
    }
    tours[n] = joues;
  }
  return { tours, arret: null };
}

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T86.spec.ts / T95.spec.ts. */

function findRepoRoot(): string {
  let dir: string;
  try {
    dir = path.dirname(fileURLToPath(import.meta.url));
  } catch {
    dir = process.cwd();
  }
  for (let i = 0; i < 12; i += 1) {
    if (fs.existsSync(path.join(dir, '.git')) || fs.existsSync(path.join(dir, 'pnpm-workspace.yaml'))) {
      return dir;
    }
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return process.cwd();
}
const REPO = findRepoRoot();

function rendu(v: unknown): string {
  try {
    return JSON.stringify(v) ?? String(v);
  } catch {
    return String(v);
  }
}
const court = (s: string, n = 900): string => (s.length <= n ? s : `${s.slice(0, n)}…`);
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const sha256 = (b: string | Buffer): string => createHash('sha256').update(b).digest('hex');

function exige(condition: boolean, sain: string, defaut: string): void {
  expect(condition ? sain : court(defaut, 6000)).toBe(sain);
}
function aucunDefaut(defauts: string[], sain: string): void {
  const n = defauts.length;
  exige(n === 0, sain, `${String(n)} DEFAUT(S) : ${defauts.slice(0, 40).join(' || ')}${n > 40 ? ' || …' : ''}`);
}
/** Egalite numerique a tolerance relative (et absolue pres de 0) ; une chaine decimale est lue. */
function proche(recu: unknown, attendu: number, tol = 1e-9): boolean {
  const x = typeof recu === 'string' && recu.trim() !== '' ? Number(recu) : recu;
  return typeof x === 'number' && Number.isFinite(x) && Math.abs(x - attendu) <= tol * Math.max(1, Math.abs(attendu));
}
function egalEntier(recu: unknown, attendu: number): boolean {
  if (typeof recu === 'number') return recu === attendu;
  if (typeof recu === 'string' && /^-?\d+$/.test(recu.trim())) return Number(recu) === attendu;
  return false;
}

/* ════════════════════════════════════ PostgreSQL REEL (ADR-028 L127) */

const RUN = `t96_${process.pid.toString(36)}_${Date.now().toString(36)}`;

const SOCKET_DIR = ((): string => {
  const h = process.env.PGHOST;
  if (h !== undefined && h.startsWith('/') && fs.existsSync(h)) return h;
  return '/var/run/postgresql';
})();
const PG_USER = process.env.PGUSER ?? os.userInfo().username;

function dsnFor(db: string): string {
  return `postgresql://${encodeURIComponent(PG_USER)}@/${encodeURIComponent(db)}?host=${encodeURIComponent(SOCKET_DIR)}`;
}
function psql(db: string, sql: string): { ok: boolean; out: string } {
  try {
    const out = execFileSync('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsnFor(db), '-c', sql], {
      encoding: 'utf8',
      timeout: 120_000,
      maxBuffer: 512 * 1024 * 1024,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    return { ok: true, out: out.trim() };
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string };
    return { ok: false, out: `${err.stdout ?? ''}${err.stderr ?? ''}${err.message ?? ''}`.trim() };
  }
}
function psqlFichier(db: string, fichier: string): { ok: boolean; out: string } {
  try {
    const out = execFileSync('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsnFor(db), '-f', fichier], {
      encoding: 'utf8',
      timeout: 300_000,
      maxBuffer: 64 * 1024 * 1024,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    return { ok: true, out: out.trim() };
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string };
    return { ok: false, out: `${err.stdout ?? ''}${err.stderr ?? ''}${err.message ?? ''}`.trim() };
  }
}
const ADMIN_DB = ((): string => {
  for (const cand of ['postgres', PG_USER, 'template1']) {
    if (psql(cand, 'SELECT 1').ok) return cand;
  }
  return 'postgres';
})();

const BASES_CREEES: string[] = [];
const REPERTOIRES_CREES: string[] = [];

function creerBase(suffixe: string): string {
  const nom = `bench_${RUN}_${suffixe}`.toLowerCase().slice(0, 60);
  psql(ADMIN_DB, `DROP DATABASE IF EXISTS "${nom}" WITH (FORCE)`);
  const r = psql(ADMIN_DB, `CREATE DATABASE "${nom}"`);
  exige(r.ok, 'base-postgresql-creee', `POSTGRESQL-INDISPONIBLE ${nom} : ${court(r.out, 400)}`);
  BASES_CREEES.push(nom);
  return nom;
}
/** Hors du depot du banc (ADR-022 decision 1) : sous le repertoire temporaire. */
function repertoireJetable(prefixe: string): string {
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t96-${prefixe}-`)));
  REPERTOIRES_CREES.push(d);
  return d;
}

afterAll(() => {
  for (const db of BASES_CREEES) psql(ADMIN_DB, `DROP DATABASE IF EXISTS "${db}" WITH (FORCE)`);
  for (const dir of REPERTOIRES_CREES) {
    try {
      fs.rmSync(dir, { recursive: true, force: true });
    } catch {
      /* best effort */
    }
  }
});

const sqlLit = (s: string): string => `'${s.replace(/'/g, "''")}'`;
const jsonb = (v: unknown): string => `${sqlLit(JSON.stringify(v))}::jsonb`;

function lignes<T = Json>(db: string, sql: string): T[] {
  const r = psql(db, sql);
  if (!r.ok || r.out === '') return [];
  const out: T[] = [];
  for (const l of r.out.split('\n')) {
    if (l.trim() === '') continue;
    try {
      out.push(JSON.parse(l) as T);
    } catch {
      /* ligne illisible : ignoree */
    }
  }
  return out;
}
function tableExiste(db: string, table: string): boolean {
  const r = psql(db, `SELECT to_regclass(${sqlLit(table)}) IS NOT NULL`);
  return r.ok && r.out === 't';
}

/* ─────────────────────────────── la commande, observee comme un PROCESSUS */

function entreesCli(): { label: string; argv: string[] }[] {
  const out: { label: string; argv: string[] }[] = [];
  const dir = path.join(REPO, 'apps', 'cli');
  const ajouter = (label: string, f: string): void => {
    if (!fs.existsSync(f) || !fs.statSync(f).isFile()) return;
    if (out.some((c) => c.argv[0] === f)) return;
    out.push({ label, argv: [f] });
  };
  const manifest = path.join(dir, 'package.json');
  if (fs.existsSync(manifest)) {
    try {
      const j = JSON.parse(fs.readFileSync(manifest, 'utf8')) as Json;
      const bin = j.bin;
      if (typeof bin === 'string') ajouter('apps/cli:bin', path.resolve(dir, bin));
      else if (bin !== null && typeof bin === 'object') {
        for (const v of Object.values(bin as Json)) if (typeof v === 'string') ajouter('apps/cli:bin', path.resolve(dir, v));
      }
      if (typeof j.main === 'string') ajouter('apps/cli:main', path.resolve(dir, j.main));
    } catch {
      /* manifeste illisible : on retombe sur les chemins usuels */
    }
  }
  for (const rel of ['dist/index.js', 'dist/cli.js', 'bin/bench.js', 'index.js']) {
    ajouter(`apps/cli:${rel}`, path.join(dir, rel));
  }
  return out;
}

type Tentative = { label: string; argv: string[]; exit: number | null; stdout: string; stderr: string };

function executer(argv: string[], env: NodeJS.ProcessEnv): Promise<{ exit: number | null; stdout: string; stderr: string }> {
  return new Promise((resolve) => {
    const p = spawn('node', argv, { cwd: REPO, env, stdio: ['ignore', 'pipe', 'pipe'] });
    const out: Buffer[] = [];
    const err: Buffer[] = [];
    p.stdout.on('data', (b: Buffer) => out.push(b));
    p.stderr.on('data', (b: Buffer) => err.push(b));
    const minuterie = setTimeout(() => p.kill('SIGKILL'), PROC_TIMEOUT_MS);
    p.on('close', (code) => {
      clearTimeout(minuterie);
      resolve({ exit: code, stdout: Buffer.concat(out).toString('utf8'), stderr: Buffer.concat(err).toString('utf8') });
    });
    p.on('error', (e) => {
      clearTimeout(minuterie);
      resolve({ exit: null, stdout: '', stderr: String(e) });
    });
  });
}

function jsonDeSortie(s: string): Json | null {
  const essai = (t: string): Json | null => {
    try {
      const v = JSON.parse(t) as unknown;
      return estObjet(v) ? v : null;
    } catch {
      return null;
    }
  };
  const direct = essai(s.trim());
  if (direct !== null) return direct;
  const i = s.indexOf('{');
  const j = s.lastIndexOf('}');
  if (i >= 0 && j > i) {
    const bloc = essai(s.slice(i, j + 1));
    if (bloc !== null) return bloc;
  }
  return null;
}

/**
 * Construction UNE fois, AVANT toute commande : les conduites tournent en
 * parallele, aucune ne doit voir `dist/` reecrit sous elle.
 */
let CONSTRUCTION: Tentative | null = null;
function construireUneFois(): Tentative {
  if (CONSTRUCTION !== null) return CONSTRUCTION;
  try {
    execFileSync('pnpm', ['build'], { cwd: REPO, encoding: 'utf8', timeout: BUILD_TIMEOUT_MS, maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
    CONSTRUCTION = { label: 'pnpm build', argv: ['pnpm', 'build'], exit: 0, stdout: 'build ok', stderr: '' };
  } catch (e) {
    const err = e as { status?: number | null; stdout?: unknown; stderr?: unknown };
    CONSTRUCTION = { label: 'pnpm build', argv: ['pnpm', 'build'], exit: err.status ?? null, stdout: String(err.stdout ?? ''), stderr: String(err.stderr ?? '') };
  }
  return CONSTRUCTION;
}

type AppelCli = { resultat: Json | null; exit: number | null; tentatives: Tentative[] };

async function lancer(sousCommande: string, drapeaux: string[], env: NodeJS.ProcessEnv): Promise<AppelCli> {
  const tentatives: Tentative[] = [construireUneFois()];
  let dernierExit: number | null = null;
  for (const c of entreesCli()) {
    const argv = [...c.argv, sousCommande, ...drapeaux];
    const r = await executer(argv, env);
    dernierExit = r.exit;
    const j = jsonDeSortie(r.stdout);
    tentatives.push({ label: c.label, argv, exit: r.exit, stdout: r.stdout, stderr: r.stderr });
    if (j !== null) return { resultat: j, exit: r.exit, tentatives };
  }
  return { resultat: null, exit: dernierExit, tentatives };
}

function messageEchec(label: string, appel: AppelCli): string {
  return `${label} : ${
    appel.tentatives
      .map((t) => `${t.label} [exit ${String(t.exit)}] ${court(`${t.stdout}${t.stderr}`, 600).split('\n').slice(0, 4).join(' / ')}`)
      .join(' | ') || 'aucune entree candidate dans apps/cli'
  }`;
}
const sortieDe = (a: AppelCli): string =>
  a.tentatives
    .filter((t) => t.label !== 'pnpm build')
    .map((t) => `${t.stdout}\n${t.stderr}`)
    .join('\n');

/* ═════════════════════════════════════════════ A1 : la base fabriquee (T95) */

const SCHEMAS = `
CREATE TABLE IF NOT EXISTS bench_pilot_conduct_trajectories (
  campaign_id text NOT NULL, trajectory_key text NOT NULL, parent_project_id text NOT NULL,
  scenario_id text NOT NULL, configuration_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (campaign_id, trajectory_key));
CREATE TABLE IF NOT EXISTS bench_pilot_conduct_periods (
  campaign_id text NOT NULL, trajectory_key text NOT NULL, period_index integer NOT NULL, model_call_ids jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (campaign_id, trajectory_key, period_index));
CREATE TABLE IF NOT EXISTS bench_f_platform_pilot_periods (
  trajectory_key text NOT NULL, period_index integer NOT NULL, period_key text NOT NULL, configuration_id text NOT NULL,
  arm text, repetition integer, seed text NOT NULL, commit_sha text NOT NULL, workspace_dir text NOT NULL,
  targeted jsonb NOT NULL, differential jsonb NOT NULL, regressions jsonb NOT NULL, tokens jsonb NOT NULL,
  turns integer, duration_ms double precision, cost_usd double precision, code_quality jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_key, period_index));
ALTER TABLE bench_f_platform_pilot_periods ADD COLUMN IF NOT EXISTS background jsonb;
CREATE TABLE IF NOT EXISTS bench_qa_gate_turns (
  trajectory_key text NOT NULL, period_index integer NOT NULL, turn integer NOT NULL, red_clauses jsonb NOT NULL,
  commit_sha text NOT NULL, tokens jsonb NOT NULL, qa_seed text NOT NULL, session_id text NOT NULL,
  workspace_dir text NOT NULL, usage jsonb NOT NULL, raw_output text NOT NULL, wall_ms double precision,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (trajectory_key, period_index, turn));
CREATE TABLE IF NOT EXISTS bench_token_ledger_sessions (
  session_id text NOT NULL, campaign_id text, status text NOT NULL, detail text NOT NULL DEFAULT '',
  raw_stream text NOT NULL, raw_otel jsonb NOT NULL, raw_otel_metrics jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS bench_token_ledger (
  session_id text NOT NULL, rank integer NOT NULL, request_id text NOT NULL, message_id text, agent_id text,
  parent_tool_use_id text, model text NOT NULL, input_tokens bigint NOT NULL, output_tokens bigint NOT NULL,
  cache_read_tokens bigint NOT NULL, cache_creation_tokens bigint NOT NULL, PRIMARY KEY (session_id, rank));
CREATE TABLE IF NOT EXISTS bench_token_ledger_tools (
  session_id text NOT NULL, tool_use_id text NOT NULL, request_id text, tool_name text NOT NULL, category text NOT NULL,
  input_size_bytes bigint NOT NULL, result_size_bytes bigint, duration_ms bigint, success boolean,
  PRIMARY KEY (session_id, tool_use_id));
CREATE TABLE IF NOT EXISTS bench_token_ledger_costs (
  session_id text NOT NULL, category text NOT NULL, input_tokens bigint NOT NULL, direct_output_tokens bigint NOT NULL,
  direct_cache_creation_tokens bigint NOT NULL, persistence_cache_read_tokens bigint NOT NULL,
  PRIMARY KEY (session_id, category));
CREATE TABLE IF NOT EXISTS bench_test_hook_calls (
  session_id text NOT NULL, tool_use_id text NOT NULL, campaign_id text, command text NOT NULL,
  test_command text NOT NULL, chained_lost jsonb NOT NULL, outcome text NOT NULL, tests_total integer NOT NULL,
  tests_failed integer NOT NULL, duration_ms integer NOT NULL, message text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());
`;

const cleFabriquee = (campagne: string, b: string, r: number): string => `${campagne}--g0--net-clone--cfg-t96-${b.toLowerCase()}--rep${String(r)}`;
const shaCourt = (s: string): string => sha256(s).slice(0, 40);

/** SQL d'une session fabriquee : grand livre (un appel par ligne), cout ventile en `texte`, jetons. */
function sqlDeSessionFabriquee(sid: string, campagne: string, appels: Appel[]): { sql: string[]; tokens: Json } {
  const sql: string[] = [];
  const tot: Quad = [0, 0, 0, 0];
  for (const a of appels) for (let i = 0; i < 4; i += 1) tot[i] = (tot[i] as number) + (a.q[i] as number);
  sql.push(`INSERT INTO bench_token_ledger_sessions(session_id, campaign_id, status, raw_stream, raw_otel) VALUES (${sqlLit(sid)}, ${sqlLit(campagne)}, 'reconcilie', '', '[]'::jsonb);`);
  appels.forEach((a, i) => {
    sql.push(
      `INSERT INTO bench_token_ledger(session_id, rank, request_id, message_id, agent_id, parent_tool_use_id, model, input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens) VALUES (${sqlLit(sid)}, ${String(i + 1)}, ${sqlLit(`req-${sid}-${String(i + 1)}`)}, ${sqlLit(`msg-${sid}-${String(i + 1)}`)}, NULL, NULL, ${sqlLit(a.model)}, ${String(a.q[0])}, ${String(a.q[1])}, ${String(a.q[3])}, ${String(a.q[2])});`,
    );
  });
  sql.push(`INSERT INTO bench_token_ledger_costs VALUES (${sqlLit(sid)}, 'texte', ${String(tot[0])}, ${String(tot[1])}, ${String(tot[2])}, ${String(tot[3])});`);
  const total = tot[0] + tot[1] + tot[2] + tot[3];
  return { sql, tokens: { input_fresh: tot[0], output: tot[1], cache_write_5m: 0, cache_write_1h: tot[2], cache_write_unresolved: 0, cache_read: tot[3], total } };
}

/** SQL d'une trajectoire fabriquee : ligne de campagne, tours, sessions, lignes notees. */
function sqlDeTrajectoireFabriquee(campagne: string, b: string, r: number, model: string, periodes: string[][][], modeleForce?: string): string[] {
  const tk = cleFabriquee(campagne, b, r);
  const sql: string[] = [
    `INSERT INTO bench_pilot_conduct_trajectories(campaign_id, trajectory_key, parent_project_id, scenario_id, configuration_id) VALUES (${sqlLit(campagne)}, ${sqlLit(tk)}, 'f-platform-net', 'F-PLATFORM', ${sqlLit(`cfg-t96-${b.toLowerCase()}`)});`,
  ];
  periodes.forEach((tours, idx) => {
    const n = idx + 1;
    const tokensPeriode: Record<string, number> = {};
    tours.forEach((noms, t) => {
      const sid = `${campagne}-${b}-r${String(r)}-p${String(n)}-t${String(t)}`;
      const appels: Appel[] = noms.map((x, i) => ({ model: modeleForce !== undefined && i === 0 ? modeleForce : model, q: A1_APPELS[x] as Quad }));
      const s = sqlDeSessionFabriquee(sid, campagne, appels);
      sql.push(...s.sql);
      for (const [c, v] of Object.entries(s.tokens)) tokensPeriode[c] = (tokensPeriode[c] ?? 0) + (v as number);
      sql.push(
        `INSERT INTO bench_qa_gate_turns(trajectory_key, period_index, turn, red_clauses, commit_sha, tokens, qa_seed, session_id, workspace_dir, usage, raw_output, wall_ms) VALUES (${sqlLit(tk)}, ${String(n)}, ${String(t)}, ${jsonb(t === 0 ? [] : [CLAUSE_CASSEE])}, ${sqlLit(shaCourt(`${sid}-commit`))}, ${jsonb(s.tokens)}, ${sqlLit(`t96-qa-seed-${String(r)}-${String(n)}`)}, ${sqlLit(sid)}, '/tmp/t96-espace', '{}'::jsonb, '', 1000);`,
      );
    });
    const dernier = `${campagne}-${b}-r${String(r)}-p${String(n)}-t${String(tours.length - 1)}`;
    sql.push(
      `INSERT INTO bench_f_platform_pilot_periods(trajectory_key, period_index, period_key, configuration_id, arm, repetition, seed, commit_sha, workspace_dir, targeted, differential, regressions, tokens, turns, duration_ms, cost_usd, code_quality) VALUES (${sqlLit(tk)}, ${String(n)}, ${sqlLit(`P0${String(n)}`)}, ${sqlLit(`cfg-t96-${b.toLowerCase()}`)}, ${sqlLit(b)}, ${String(r)}, ${sqlLit(`t96-seed-${String(r)}-${String(n)}`)}, ${sqlLit(shaCourt(`${dernier}-commit`))}, '/tmp/t96-espace', ${jsonb({ 'P1.R1': { score: 1 }, [CLAUSE_CASSEE]: { score: 1 } })}, ${jsonb({ score: 1 })}, '[]'::jsonb, ${jsonb(tokensPeriode)}, ${String(tours.length)}, 60000, 0, '{}'::jsonb);`,
    );
    sql.push(`INSERT INTO bench_pilot_conduct_periods(campaign_id, trajectory_key, period_index, model_call_ids) VALUES (${sqlLit(campagne)}, ${sqlLit(tk)}, ${String(n)}, '[]'::jsonb);`);
  });
  return sql;
}

type ScenarioA1 = { peuplement: { ok: boolean; out: string }; appel: AppelCli; inconnu: AppelCli; lignesGrandLivre: number };

let SCENARIO_A1: Promise<ScenarioA1> | null = null;
function scenarioA1(): Promise<ScenarioA1> {
  if (SCENARIO_A1 === null) SCENARIO_A1 = construireScenarioA1();
  return SCENARIO_A1;
}

const CAMPAGNE_A1 = `t96-prix-${RUN}`;
const INCONNU_A1 = `t96-inconnu-${RUN}`;

async function construireScenarioA1(): Promise<ScenarioA1> {
  construireUneFois();
  const db = creerBase('prix');
  const seau = `bench-${RUN}-prix`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);
  const sql: string[] = [SCHEMAS];
  for (const [b, p] of Object.entries(A1_PLAN)) sql.push(...sqlDeTrajectoireFabriquee(CAMPAGNE_A1, b, 1, p.model, p.periodes));
  // Campagne INCONNU : une trajectoire HK-T dont le premier appel de chaque session porte un modele hors table.
  sql.push(...sqlDeTrajectoireFabriquee(INCONNU_A1, 'HK-T', 1, MODELE_HAIKU, (A1_PLAN['HK-T'] as { periodes: string[][][] }).periodes, MODELE_INCONNU));
  const dir = repertoireJetable('sql');
  const fichier = path.join(dir, 'campagne.sql');
  fs.writeFileSync(fichier, `BEGIN;\n${sql.join('\n')}\nCOMMIT;\n`);
  const peuplement = psqlFichier(db, fichier);
  const lignesGrandLivre = Number(psql(db, 'SELECT COUNT(*) FROM bench_token_ledger').out || 'NaN');
  const env: NodeJS.ProcessEnv = { ...process.env };
  const appel = await lancer('net-analysis', ['--campaign-id', CAMPAGNE_A1, '--postgres-database', db, '--s3-bucket', seau], env);
  const inconnu = await lancer('net-analysis', ['--campaign-id', INCONNU_A1, '--postgres-database', db, '--s3-bucket', seau], env);
  return { peuplement, appel, inconnu, lignesGrandLivre };
}

function exigePreconditionsA1(s: ScenarioA1): void {
  exige(s.peuplement.ok, 'campagne-fabriquee-en-base', `PRECONDITION peuplement : ${court(s.peuplement.out, 800)}`);
  const defauts: string[] = [];
  // 5 + 4 sessions... : T 2 appels, HK-T 4, HK-H 5, inconnu 4.
  if (s.lignesGrandLivre !== 15) defauts.push(`lignes du grand livre fabrique : ${String(s.lignesGrandLivre)}, attendu 15`);
  // L'oracle direct retombe sur les valeurs ecrites a la main (IV.1).
  for (const [k, v] of Object.entries(A1_PRIX_APPELS)) {
    const p = prixAppel({ model: MODELE_HAIKU, q: A1_APPELS[k] as Quad });
    if (!proche(p, v, 1e-12)) defauts.push(`oracle ${k} : ${String(p)}, ecrit ${String(v)}`);
  }
  const prompt = (k: string): number => {
    const q = A1_APPELS[k] as Quad;
    return q[0] + q[2] + q[3];
  };
  if (prompt('a2') !== SEUIL_PROMPT || !(prompt('a1') > SEUIL_PROMPT) || !(prompt('a4') > SEUIL_PROMPT)) defauts.push('prompts des appels de part et d autre du seuil');
  for (const [b, p] of Object.entries(A1_PLAN)) {
    const prix = prixAppels(p.periodes.flat().flat().map((x) => ({ model: p.model, q: A1_APPELS[x] as Quad })));
    if (!proche(prix, A1_PRIX_ATTENDUS[b] as number, 1e-12)) defauts.push(`oracle prix ${b} : ${String(prix)}, ecrit ${String(A1_PRIX_ATTENDUS[b])}`);
  }
  exige(defauts.length === 0, 'oracle-du-prix-conforme-au-calcul-a-la-main', `PRECONDITION oracle : ${defauts.join(' ; ')}`);
}

/* ════════════════════════ faux executable claude (reprise T47/.../T86) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'T96', 't96-garde-fou-derive.mjs');
const CANDIDAT_REFERENCE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference-candidate.mjs');
const MANIFESTE_T76 = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t76-claude-cli-f-platform-two-arms.json');

/** Garde explicite — JAMAIS la vraie CLI (`/opt/node22/bin/claude` ou toute autre). */
function verifierFauxEnTetePath(env: NodeJS.ProcessEnv): void {
  const dirs = (env.PATH ?? '').split(path.delimiter).filter((d) => d.length > 0);
  let trouve: string | null = null;
  for (const d of dirs) {
    const cand = path.join(d, 'claude');
    if (fs.existsSync(cand)) {
      trouve = cand;
      break;
    }
  }
  exige(
    trouve !== null && path.resolve(trouve) === path.resolve(CLAUDE_FIXTURE_BIN),
    'claude-resout-vers-le-faux-executable-de-cette-suite',
    `DANGER-APPEL-REEL-POSSIBLE : claude resout vers ${rendu(trouve)}, attendu ${rendu(CLAUDE_FIXTURE_BIN)}`,
  );
}

function envFauxClaude(extra: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    PGHOST: SOCKET_DIR,
    PGUSER: PG_USER,
    PATH: `${CLAUDE_FIXTURE_BIN_DIR}${path.delimiter}${process.env.PATH ?? ''}`,
    ...extra,
  };
  // Aucun appel reel, et rien de la suite ne fuit vers le candidat.
  delete env.ANTHROPIC_API_KEY;
  delete env.ANTHROPIC_AUTH_TOKEN;
  delete env.CLAUDECODE;
  delete env.GH_TOKEN;
  delete env.GITHUB_TOKEN;
  for (const k of Object.keys(env)) if (k.startsWith('CLAUDE_CODE_')) delete env[k];
  delete env.BENCH_DROP_CLAUSE;
  delete env.BENCH_TRAFFIC_LOG;
  delete env.BENCH_FAULT_LOCK;
  delete env.BENCH_CALIBRATION_DIR;
  verifierFauxEnTetePath(env);
  return env;
}

/* ══════════════════════════════════════════════════════ journaux du faux */

interface SessionJournal {
  id: string;
  run: string;
  at: number;
  fin: number | null;
  cwd: string;
  espace: string;
  label: string | null;
  periode: number;
  tour: number;
  modele: string;
  session_id: string;
  hors_plan: boolean;
  appels: { request_id: string; input: number; output: number; cache_creation: number; cache_read: number }[];
}

function lireSessions(etat: string): SessionJournal[] {
  const dir = path.join(etat, 'sessions');
  if (!fs.existsSync(dir)) return [];
  const out: SessionJournal[] = [];
  for (const f of fs.readdirSync(dir)) {
    try {
      out.push(JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')) as SessionJournal);
    } catch {
      /* journal partiel : ignore */
    }
  }
  return out.sort((a, b) => a.at - b.at);
}
function erreursDeDerivation(etat: string): string {
  const racine = path.join(etat, 'derive-log');
  if (!fs.existsSync(racine)) return '';
  let s = '';
  for (const d of fs.readdirSync(racine)) {
    const f = path.join(racine, d, 'errors.log');
    if (fs.existsSync(f)) s += `[${d}] ${fs.readFileSync(f, 'utf8')}`;
  }
  return s;
}

/* ═════════════════════════════════════════════════ lignes persistees */

interface LigneTour {
  trajectory_key: string;
  period_index: number;
  turn: number;
  red_clauses: unknown;
  tokens: unknown;
  session_id: string;
}
interface LigneNotee {
  trajectory_key: string;
  period_index: number;
  targeted: Record<string, { score?: number }> | null;
  differential: { score?: number } | null;
  regressions: unknown;
  tokens: unknown;
  turns: unknown;
}

const totalJetons = (v: unknown): number | null => (estObjet(v) && typeof v.total === 'number' ? v.total : null);

/* ══════════════════════════════════════════════ A2/A3 : le scenario, une fois */

const espaceDe = (cle: string): string => sha256(cle).slice(0, 24);
const cleDe = (campagne: string, l: Label): string => {
  const t = TRAJECTOIRES[l];
  return `${campagne}--g0--${CLONE}--${CONFIGURATION[t.arm]}--rep${String(t.rep)}`;
};

interface Conduite {
  label: string;
  db: string;
  campagne: string;
  appel: AppelCli;
  trajectoires: string[];
  tours: LigneTour[];
  notees: LigneNotee[];
  arretsPresents: boolean;
  arrets: Json[];
  grandLivreHaiku: number;
  sessions: SessionJournal[];
}

interface Refus {
  et: string;
  attendu: (sortie: string) => string[];
  appel: AppelCli;
  sessions: number;
}

interface ScenarioConduite {
  preconditions: string[];
  N: Conduite;
  G: Conduite;
  refus: Refus[];
  rapport: AppelCli;
  fichierPlafonds: string;
}

let SCENARIO_C: Promise<ScenarioConduite> | null = null;
function scenarioConduite(): Promise<ScenarioConduite> {
  if (SCENARIO_C === null) SCENARIO_C = construireScenarioConduite();
  return SCENARIO_C;
}

async function construireScenarioConduite(): Promise<ScenarioConduite> {
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  construireUneFois();
  const preconditions: string[] = [];
  const etat = repertoireJetable('etat');
  const seau = (s: string): string => `bench-${RUN}-${s}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);
  const campN = `t96-n-${RUN}-${randomUUID()}`;
  const campG = `t96-g-${RUN}-${randomUUID()}`;

  /* ── le plan du faux (IV.2), indexe par le nom de l'espace de chaque trajectoire de N et de G ── */
  const trajectoiresDuPlan: Json = {};
  for (const camp of [campN, campG]) {
    for (const l of LABELS) trajectoiresDuPlan[espaceDe(cleDe(camp, l))] = { label: l, periods: PLAN_FAUX[l] };
  }
  const fichierPlan = path.join(etat, 'plan-t96.json');
  fs.writeFileSync(fichierPlan, JSON.stringify({ clause: CLAUSE_CASSEE, calls: GENRES_APPEL, trajectories: trajectoiresDuPlan }, null, 2));

  /* ── les fichiers de plafonds (II.2) ── */
  const ecrirePlafonds = (nom: string, periods: Record<string, number>): { fichier: string; sha: string } => {
    const fichier = path.join(etat, nom);
    const octets = `${JSON.stringify({ schema: 'bench.guardrail.caps/1', periods }, null, 2)}\n`;
    fs.writeFileSync(fichier, octets);
    return { fichier, sha: sha256(octets) };
  };
  const plafonds = ecrirePlafonds('caps-t96.json', PLAFONDS);
  const incomplet = ecrirePlafonds('caps-t96-incomplet.json', { '1': PLAFONDS['1'] as number, '2': PLAFONDS['2'] as number });
  const fantome = path.join(etat, 'caps-t96-fantome.json');
  const autreSha = sha256('t96 : une autre version du fichier de plafonds');

  /* ── les manifestes (II.2) ── */
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const consigne = ((brut.arms ?? []) as { arm: string; method_instruction: string | null }[]).find((b) => b.arm === 'B')?.method_instruction ?? '';
  if (consigne === '') preconditions.push('PRECONDITION consigne du bras B absente du manifeste de T76');
  const modele = { name: MODELE_HAIKU, effort: 'high' };
  const manifeste = (gardeFou: { 'HK-T'?: Json; 'HK-H'?: Json }): Json => ({
    schema: 'bench.pilot.manifest/1',
    corpus: { groups: [{ source_parent_project_id: GROUPE, source_scenario_id: 'F-PLATFORM', clone_instance_ids: [CLONE] }] },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: [CONFIGURATION['HK-T'], CONFIGURATION['HK-H']],
    arms: [
      { arm: 'HK-T', configuration: CONFIGURATION['HK-T'], label: 'HK-T', method_instruction: null, model: modele, ...(gardeFou['HK-T'] !== undefined ? { guardrail: gardeFou['HK-T'] } : {}) },
      {
        arm: 'HK-H',
        configuration: CONFIGURATION['HK-H'],
        label: 'HK-H',
        method_instruction: consigne,
        test_hook: true,
        model: modele,
        ...(gardeFou['HK-H'] !== undefined ? { guardrail: gardeFou['HK-H'] } : {}),
      },
    ],
    repetitions: 2,
    periods_per_trajectory: DERNIERE_PERIODE,
    qa_gate: true,
  });
  // HK-T : chemin RELATIF au manifeste ; HK-H : chemin ABSOLU.
  const gfRelatif: Json = { caps_file: path.basename(plafonds.fichier), caps_sha256: plafonds.sha, max_corrections: MAX_CORRECTIONS };
  const gfAbsolu: Json = { caps_file: plafonds.fichier, caps_sha256: plafonds.sha, max_corrections: MAX_CORRECTIONS };
  const ecrireManifeste = (nom: string, m: Json): string => {
    const f = path.join(etat, nom);
    fs.writeFileSync(f, JSON.stringify(m, null, 2));
    return f;
  };
  const manifesteN = ecrireManifeste('manifest-t96-n.json', manifeste({}));
  const manifesteG = ecrireManifeste('manifest-t96-g.json', manifeste({ 'HK-T': gfRelatif, 'HK-H': gfAbsolu }));
  const manifesteR1 = ecrireManifeste('manifest-t96-r1.json', manifeste({ 'HK-T': gfRelatif, 'HK-H': { ...gfAbsolu, caps_sha256: autreSha } }));
  const manifesteR2 = ecrireManifeste('manifest-t96-r2.json', manifeste({ 'HK-T': gfRelatif, 'HK-H': { caps_file: incomplet.fichier, caps_sha256: incomplet.sha, max_corrections: MAX_CORRECTIONS } }));
  const manifesteR3 = ecrireManifeste('manifest-t96-r3.json', manifeste({ 'HK-T': gfRelatif, 'HK-H': { caps_file: fantome, caps_sha256: autreSha, max_corrections: MAX_CORRECTIONS } }));

  const envDe = (etiquette: string): NodeJS.ProcessEnv =>
    envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log', etiquette),
      BENCH_FAKE_CLAUDE_T96_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_T96_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T96_PLAN: fichierPlan,
    });
  const drapeaux = (m: string, camp: string, db: string, etiquette: string): string[] => [
    m,
    '--campaign-id', camp,
    '--postgres-database', db,
    '--s3-bucket', seau(etiquette),
    '--mode', 'recorded',
    '--provider', 'claude-cli',
    '--live',
    '--candidate-workspace-root', repertoireJetable(`ws-${etiquette.toLowerCase()}`),
  ];

  /* ── N, G et les trois refus, en parallele ── */
  const dbN = creerBase('n');
  const dbG = creerBase('g');
  const dbR = [creerBase('r1'), creerBase('r2'), creerBase('r3')];
  const campR = [1, 2, 3].map((i) => `t96-r${String(i)}-${RUN}-${randomUUID()}`);
  const [appelN, appelG, appelR1, appelR2, appelR3] = await Promise.all([
    lancer('pilot-conduct', drapeaux(manifesteN, campN, dbN, 'N'), envDe('N')),
    lancer('pilot-conduct', drapeaux(manifesteG, campG, dbG, 'G'), envDe('G')),
    lancer('pilot-conduct', drapeaux(manifesteR1, campR[0] as string, dbR[0] as string, 'R1'), envDe('R1')),
    lancer('pilot-conduct', drapeaux(manifesteR2, campR[1] as string, dbR[1] as string, 'R2'), envDe('R2')),
    lancer('pilot-conduct', drapeaux(manifesteR3, campR[2] as string, dbR[2] as string, 'R3'), envDe('R3')),
  ]);
  const sessions = lireSessions(etat);

  const lire = (label: string, db: string, campagne: string, appel: AppelCli): Conduite => {
    const ofCampaign = `SELECT trajectory_key FROM bench_pilot_conduct_trajectories WHERE campaign_id = ${sqlLit(campagne)}`;
    const arretsPresents = tableExiste(db, 'bench_guardrail_stops');
    const r = psql(db, `SELECT trajectory_key FROM bench_pilot_conduct_trajectories WHERE campaign_id = ${sqlLit(campagne)} ORDER BY trajectory_key`);
    return {
      label,
      db,
      campagne,
      appel,
      trajectoires: r.ok ? r.out.split('\n').map((x) => x.trim()).filter((x) => x !== '') : [],
      tours: lignes<LigneTour>(
        db,
        `SELECT row_to_json(x) FROM (SELECT trajectory_key, period_index, turn, red_clauses, tokens, session_id FROM bench_qa_gate_turns WHERE trajectory_key IN (${ofCampaign}) ORDER BY trajectory_key, period_index, turn) x`,
      ),
      notees: lignes<LigneNotee>(
        db,
        `SELECT row_to_json(x) FROM (SELECT trajectory_key, period_index, targeted, differential, regressions, tokens, turns FROM bench_f_platform_pilot_periods WHERE trajectory_key IN (${ofCampaign}) ORDER BY trajectory_key, period_index) x`,
      ),
      arretsPresents,
      arrets: arretsPresents ? lignes(db, `SELECT row_to_json(x) FROM (SELECT * FROM bench_guardrail_stops WHERE campaign_id = ${sqlLit(campagne)}) x`) : [],
      grandLivreHaiku: Number(
        psql(
          db,
          `SELECT COUNT(*) FROM bench_token_ledger WHERE model = ${sqlLit(MODELE_HAIKU)} AND session_id IN (SELECT session_id FROM bench_qa_gate_turns WHERE trajectory_key IN (${ofCampaign}))`,
        ).out || 'NaN',
      ),
      sessions: sessions.filter((x) => x.run === label),
    };
  };
  const N = lire('N', dbN, campN, appelN);
  const G = lire('G', dbG, campG, appelG);

  /* ── les refus (II.2) : message attendu ── */
  const cite = (s: string, x: string, quoi: string): string[] => (s.includes(x) ? [] : [`la sortie ne cite pas ${quoi} (${x})`]);
  const sessionsDe = (et: string): number => sessions.filter((x) => x.run === et).length;
  const refus: Refus[] = [
    {
      et: 'R1 empreinte differente',
      appel: appelR1,
      sessions: sessionsDe('R1'),
      attendu: (s) => [...cite(s, plafonds.sha, "l'empreinte reelle du fichier"), ...cite(s, autreSha, "l'empreinte declaree par le manifeste")],
    },
    {
      et: 'R2 periode manquante',
      appel: appelR2,
      sessions: sessionsDe('R2'),
      attendu: (s) => [
        ...cite(s, path.basename(incomplet.fichier), 'le fichier de plafonds'),
        ...(/\b(p[ée]riodes?|periods?)\b[^\n]{0,60}?\b3\b|\bP0?3\b|periods\s*\[\s*"?3"?\s*\]/i.test(s) ? [] : ['la sortie ne nomme pas la periode manquante (3)']),
      ],
    },
    {
      et: 'R3 fichier illisible',
      appel: appelR3,
      sessions: sessionsDe('R3'),
      attendu: (s) => [
        ...cite(s, path.basename(fantome), 'le fichier de plafonds'),
        ...(/illisible|introuvable|ENOENT|no such file|n'existe pas|inexistant/i.test(s) ? [] : ['la sortie ne dit pas que le fichier est illisible']),
      ],
    },
  ];

  /* ── le rapport de la campagne G (A3) ── */
  const rapport = await lancer('net-analysis', ['--campaign-id', campG, '--postgres-database', dbG, '--s3-bucket', seau('G-rapport')], { ...process.env });

  /* ── preconditions : le temoin N, le plan, l'oracle ── */
  if (N.appel.resultat === null || N.appel.exit !== 0) preconditions.push(`PRECONDITION ${messageEchec('pilot-conduct N (sans garde-fou)', N.appel)}`);
  for (const l of LABELS) {
    const cle = cleDe(campN, l);
    if (!N.trajectoires.includes(cle)) preconditions.push(`PRECONDITION N : trajectoire ${l} ${cle} absente de bench_pilot_conduct_trajectories (${rendu(N.trajectoires)})`);
    const vues = toursParPeriode(N.sessions.filter((x) => x.espace === espaceDe(cle)));
    if (rendu(vues) !== rendu(ATTENDU_N[l])) preconditions.push(`PRECONDITION N ${l} : sessions ${rendu(vues)}, attendu ${rendu(ATTENDU_N[l])} (le faux candidat ne se comporte pas comme prevu)`);
    const persistes = toursParPeriode(N.tours.filter((x) => x.trajectory_key === cle).map((x) => ({ periode: x.period_index, tour: x.turn })));
    if (rendu(persistes) !== rendu(ATTENDU_N[l])) preconditions.push(`PRECONDITION N ${l} : tours persistes ${rendu(persistes)}, attendu ${rendu(ATTENDU_N[l])}`);
    for (let n = 1; n <= DERNIERE_PERIODE; n += 1) {
      if (!N.notees.some((x) => x.trajectory_key === cle && x.period_index === n)) preconditions.push(`PRECONDITION N ${l} P${String(n)} : aucune ligne notee`);
    }
    // Simulation du plan sans garde-fou = ATTENDU_N ; avec garde-fou = ATTENDU_G et ARRETS.
    const sans = simuler(l, false);
    if (rendu(sans.tours) !== rendu(ATTENDU_N[l]) || sans.arret !== null) preconditions.push(`PRECONDITION oracle ${l} sans garde-fou : ${rendu(sans)}`);
    const avec = simuler(l, true);
    const a = ARRETS[l];
    const arretOk = a === undefined ? avec.arret === null : avec.arret !== null && avec.arret.period === a.period && avec.arret.cap === a.cap && avec.arret.corrections === a.corrections && proche(avec.arret.cost_usd, a.cost_usd, 1e-12);
    if (rendu(avec.tours) !== rendu(ATTENDU_G[l]) || !arretOk) preconditions.push(`PRECONDITION oracle ${l} avec garde-fou : ${rendu(avec)}, ecrit ${rendu({ tours: ATTENDU_G[l], arret: a ?? null })}`);
  }
  if (N.sessions.some((x) => x.hors_plan) || N.sessions.some((x) => x.modele !== MODELE_HAIKU)) {
    preconditions.push(`PRECONDITION N : session hors plan ou hors modele haiku (${rendu(N.sessions.filter((x) => x.hors_plan || x.modele !== MODELE_HAIKU).map((x) => [x.espace, x.modele]))})`);
  }
  const appelsN = N.sessions.reduce((s, x) => s + x.appels.length, 0);
  if (!(appelsN > 0) || N.grandLivreHaiku !== appelsN) {
    preconditions.push(`PRECONDITION N : ${String(N.grandLivreHaiku)} ligne(s) claude-haiku-5-5 dans bench_token_ledger, attendu ${String(appelsN)} (une par appel du faux : le grand livre de T90 doit porter les appels que le garde-fou chiffre)`);
  }
  if (N.arretsPresents && N.arrets.length > 0) preconditions.push(`PRECONDITION N (sans garde-fou) : ${String(N.arrets.length)} marque(s) d'arret ${court(rendu(N.arrets), 300)}`);
  for (const [k, v] of Object.entries(PRIX_GENRE)) {
    if (!proche(prixAppel({ model: MODELE_HAIKU, q: GENRES_APPEL[k] as Quad }), v, 1e-12)) preconditions.push(`PRECONDITION oracle genre ${k}`);
  }
  if (!proche(4 * (coutSession('U', 1, 0)), PRIX_U, 1e-12)) preconditions.push('PRECONDITION oracle prix de U');
  const erreurs = erreursDeDerivation(etat);
  if (erreurs.trim() !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);

  return { preconditions, N, G, refus, rapport, fichierPlafonds: plafonds.fichier };
}

/** Tours par periode, dans l'ordre d'apparition. */
function toursParPeriode(xs: { periode: number; tour: number }[]): Tours {
  const out: Tours = {};
  for (const x of xs) (out[x.periode] ??= []).push(x.tour);
  return out;
}

function exigePreconditions(s: ScenarioConduite): void {
  aucunDefaut(s.preconditions, 'temoin-sans-garde-fou-pret');
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T96 — bras Haiku 5.5 : tarif par requete et garde-fou par periode', () => {
  test(
    'T96.A1 — le prix d une trajectoire Haiku est la somme de ses appels, chacun au palier de son propre prompt (cache lu et ecrit compris) ; un modele absent de la table reste une erreur',
    async () => {
      const s = await scenarioA1();
      exigePreconditionsA1(s);
      const defauts: string[] = [];
      const r = s.appel.resultat;
      const na = r !== null && estObjet(r.net_analysis) ? r.net_analysis : null;
      if (na === null || s.appel.exit !== 0) defauts.push(messageEchec('bench net-analysis (campagne C)', s.appel));
      else {
        // II.1 : la table de tarifs.
        const tarifs = estObjet(na.tariffs) ? na.tariffs : {};
        for (const [m, t] of Object.entries(TARIFS_ATTENDUS)) {
          const e = tarifs[m];
          if (!estObjet(e)) {
            defauts.push(`tariffs["${m}"] absent`);
            continue;
          }
          for (const k of ['input', 'output', 'cache_write_1h', 'cache_read'] as const) {
            if (!proche(e[k], t[k], 1e-12)) defauts.push(`tariffs["${m}"].${k} = ${rendu(e[k])}, attendu ${String(t[k])}`);
          }
          if (t.long_context === undefined) {
            if (e.long_context !== undefined && e.long_context !== null) defauts.push(`tariffs["${m}"].long_context = ${rendu(e.long_context)}, attendu absent (pas de palier)`);
          } else {
            const lc = estObjet(e.long_context) ? e.long_context : {};
            for (const k of ['above_prompt_tokens', 'input', 'output', 'cache_write_1h', 'cache_read'] as const) {
              if (!proche(lc[k], t.long_context[k], 1e-12)) defauts.push(`tariffs["${m}"].long_context.${k} = ${rendu(lc[k])}, attendu ${String(t.long_context[k])}`);
            }
          }
        }
        // IV.1 : prix de chaque trajectoire, appel par appel.
        const prix = estObjet(na.prices) ? na.prices : {};
        const parBras = estObjet(na.by_arm) ? na.by_arm : {};
        for (const [b, attendu] of Object.entries(A1_PRIX_ATTENDUS)) {
          const l = Array.isArray(prix[b]) ? (prix[b] as unknown[]).filter(estObjet) : [];
          const e = l.find((x) => x.repetition === 1);
          if (e === undefined) defauts.push(`prices["${b}"] : aucune entree de repetition 1 (${rendu(prix[b])})`);
          else if (!proche(e.usd, attendu)) defauts.push(`prices["${b}"] rep 1 usd = ${rendu(e.usd)}, attendu ${String(attendu)} (somme appel par appel, palier du prompt de CHAQUE appel, cache lu et ecrit compris)`);
          const ba = parBras[b];
          if (!estObjet(ba) || !proche(ba.total_price_usd, attendu)) defauts.push(`by_arm["${b}"].total_price_usd = ${rendu(estObjet(ba) ? ba.total_price_usd : ba)}, attendu ${String(attendu)}`);
        }
      }
      // Un modele hors de la table : la commande echoue en le nommant, sans rapport.
      const sortie = sortieDe(s.inconnu);
      if (s.inconnu.exit === 0 || s.inconnu.tentatives.some((t) => t.label !== 'pnpm build' && t.exit === 0)) defauts.push('campagne au modele inconnu : sortie 0, attendu non nulle');
      if (s.inconnu.resultat !== null && estObjet(s.inconnu.resultat.net_analysis)) defauts.push('campagne au modele inconnu : un net_analysis a ete rendu');
      if (!sortie.includes(MODELE_INCONNU)) defauts.push(`campagne au modele inconnu : la sortie ne nomme pas ${MODELE_INCONNU} (${court(sortie, 300)})`);
      aucunDefaut(defauts, 'prix-haiku-par-requete-conforme');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T96.A2 — sous garde-fou, une trajectoire au-dela du plafond de cout de sa periode apres une session, ou a max_corrections, s arrete a cette periode avec une marque qui nomme periode et plafond, la suivante demarre ; sous les plafonds, rien ne change',
    async () => {
      const s = await scenarioConduite();
      exigePreconditions(s);
      const { G, N } = s;
      const defauts: string[] = [];
      if (G.appel.resultat === null || G.appel.exit !== 0) defauts.push(`G : ${messageEchec('pilot-conduct G (garde-fou)', G.appel)}`);
      if (G.sessions.some((x) => x.hors_plan)) defauts.push(`G : session(s) hors plan ${rendu(G.sessions.filter((x) => x.hors_plan).map((x) => x.espace))}`);
      // 1. Sessions et tours de chaque trajectoire (IV.2), aucune periode posterieure a l'arret.
      for (const l of LABELS) {
        const cle = cleDe(G.campagne, l);
        if (!G.trajectoires.includes(cle)) defauts.push(`G ${l} : trajectoire ${cle} absente (la conduite doit passer a la trajectoire suivante)`);
        const vues = toursParPeriode(G.sessions.filter((x) => x.espace === espaceDe(cle)));
        if (rendu(vues) !== rendu(ATTENDU_G[l])) defauts.push(`G ${l} : sessions ${rendu(vues)}, attendu ${rendu(ATTENDU_G[l])}`);
        const persistes = toursParPeriode(G.tours.filter((x) => x.trajectory_key === cle).map((x) => ({ periode: x.period_index, tour: x.turn })));
        if (rendu(persistes) !== rendu(ATTENDU_G[l])) defauts.push(`G ${l} : tours persistes ${rendu(persistes)}, attendu ${rendu(ATTENDU_G[l])}`);
        const a = ARRETS[l];
        const notees = G.notees.filter((x) => x.trajectory_key === cle).map((x) => x.period_index);
        const derniere = a === undefined ? DERNIERE_PERIODE : a.period;
        for (let n = 1; n < derniere; n += 1) if (!notees.includes(n)) defauts.push(`G ${l} P${String(n)} : aucune ligne notee (periode jouee avant l'arret)`);
        if (a === undefined && !notees.includes(DERNIERE_PERIODE)) defauts.push(`G ${l} P${String(DERNIERE_PERIODE)} : aucune ligne notee`);
        const posterieures = notees.filter((n) => n > derniere);
        if (posterieures.length > 0) defauts.push(`G ${l} : ligne(s) notee(s) apres l'arret a P${String(derniere)} : ${rendu(posterieures)}`);
      }
      // 2. Les trajectoires s'enchainent : chacune demarre apres la fin de la precedente.
      const bornes = LABELS.map((l) => {
        const xs = G.sessions.filter((x) => x.espace === espaceDe(cleDe(G.campagne, l)));
        return { l, debut: Math.min(...xs.map((x) => x.at)), fin: Math.max(...xs.map((x) => x.fin ?? x.at)) };
      });
      for (let i = 1; i < bornes.length; i += 1) {
        const p = bornes[i - 1] as { l: Label; debut: number; fin: number };
        const c = bornes[i] as { l: Label; debut: number; fin: number };
        if (!(Number.isFinite(c.debut) && c.debut >= p.fin)) defauts.push(`G : ${c.l} demarre (${String(c.debut)}) avant la fin de ${p.l} (${String(p.fin)})`);
      }
      // 3. La marque (II.4).
      if (!G.arretsPresents) defauts.push('G : table bench_guardrail_stops absente (aucune marque persistee)');
      else {
        for (const l of LABELS) {
          const cle = cleDe(G.campagne, l);
          const ms = G.arrets.filter((x) => x.trajectory_key === cle);
          const a = ARRETS[l];
          if (a === undefined) {
            if (ms.length > 0) defauts.push(`G ${l} (sous plafonds) : marque(s) d'arret ${rendu(ms)}`);
            continue;
          }
          if (ms.length !== 1 || ms[0] === undefined) {
            defauts.push(`G ${l} : ${String(ms.length)} marque(s) d'arret, attendu 1 (${rendu(a)})`);
            continue;
          }
          const m = ms[0];
          const t = TRAJECTOIRES[l];
          if (m.campaign_id !== G.campagne) defauts.push(`G ${l} : marque.campaign_id = ${rendu(m.campaign_id)}`);
          if (m.arm !== t.arm) defauts.push(`G ${l} : marque.arm = ${rendu(m.arm)}, attendu ${t.arm}`);
          if (!egalEntier(m.repetition, t.rep)) defauts.push(`G ${l} : marque.repetition = ${rendu(m.repetition)}, attendu ${String(t.rep)}`);
          if (!egalEntier(m.period_index, a.period)) defauts.push(`G ${l} : marque.period_index = ${rendu(m.period_index)}, attendu ${String(a.period)}`);
          if (m.cap !== a.cap) defauts.push(`G ${l} : marque.cap = ${rendu(m.cap)}, attendu ${a.cap}`);
          if (!proche(m.cost_usd, a.cost_usd)) defauts.push(`G ${l} : marque.cost_usd = ${rendu(m.cost_usd)}, attendu ${String(a.cost_usd)} (cumul de la periode, tarif a paliers)`);
          if (!egalEntier(m.corrections, a.corrections)) defauts.push(`G ${l} : marque.corrections = ${rendu(m.corrections)}, attendu ${String(a.corrections)}`);
        }
        const autres = G.arrets.filter((x) => !LABELS.some((l) => x.trajectory_key === cleDe(G.campagne, l)));
        if (autres.length > 0) defauts.push(`G : marque(s) d'arret inattendue(s) ${court(rendu(autres), 300)}`);
      }
      // 4. Sous les plafonds (U), G = N : sessions, tours, lignes notees.
      const cleUG = cleDe(G.campagne, 'U');
      const cleUN = cleDe(N.campagne, 'U');
      const toursDe = (c: Conduite, cle: string): string[] =>
        c.tours
          .filter((x) => x.trajectory_key === cle)
          // Les clauses rouges dependent de la graine de QA, propre a la CAMPAGNE (N et G different) :
          // la comparaison porte sur la periode, le tour et les jetons.
          .map((x) => rendu([x.period_index, x.turn, totalJetons(x.tokens)]));
      if (rendu(toursDe(G, cleUG)) !== rendu(toursDe(N, cleUN))) defauts.push(`U : tours de G ${rendu(toursDe(G, cleUG))} != tours de N ${rendu(toursDe(N, cleUN))}`);
      const noteesDe = (c: Conduite, cle: string): string[] =>
        c.notees
          .filter((x) => x.trajectory_key === cle)
          .map((x) =>
            rendu([
              x.period_index,
              Object.entries(x.targeted ?? {}).map(([k, v]) => [k, v.score]).sort((p, q) => String(p[0]).localeCompare(String(q[0]))),
              x.differential?.score ?? null,
              x.regressions,
              totalJetons(x.tokens),
              x.turns,
            ]),
          );
      if (noteesDe(N, cleUN).length !== DERNIERE_PERIODE) defauts.push(`U : N a ${String(noteesDe(N, cleUN).length)} ligne(s) notee(s)`);
      if (rendu(noteesDe(G, cleUG)) !== rendu(noteesDe(N, cleUN))) defauts.push(`U : lignes notees de G ${court(rendu(noteesDe(G, cleUG)), 600)} != celles de N ${court(rendu(noteesDe(N, cleUN)), 600)}`);
      aucunDefaut(defauts, 'garde-fou-par-periode-conforme');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T96.A3 — un fichier de plafonds d empreinte differente, illisible ou sans une periode fait refuser la campagne avant toute session ; le rapport rend le taux d achevement et les raisons d arret de chaque bras Haiku',
    async () => {
      const s = await scenarioConduite();
      exigePreconditions(s);
      const defauts: string[] = [];
      // 1. Les refus (II.2).
      for (const r of s.refus) {
        const sortie = sortieDe(r.appel);
        const essais = r.appel.tentatives.filter((t) => t.label !== 'pnpm build');
        if (essais.length === 0) defauts.push(`${r.et} : aucune entree de apps/cli executee`);
        if (essais.some((t) => t.exit === 0)) defauts.push(`${r.et} : sortie 0, attendu un refus (non nulle)`);
        if (r.sessions > 0) defauts.push(`${r.et} : ${String(r.sessions)} session(s) du faux claude lancee(s), attendu aucune (refus AVANT toute session)`);
        for (const d of r.attendu(sortie)) defauts.push(`${r.et} : ${d} — sortie : ${court(sortie, 400)}`);
      }
      // 2. Le rapport de la campagne G (II.6, IV.3).
      const res = s.rapport.resultat;
      const na = res !== null && estObjet(res.net_analysis) ? res.net_analysis : null;
      if (na === null || s.rapport.exit !== 0) defauts.push(messageEchec('bench net-analysis (campagne G)', s.rapport));
      else {
        const comp = estObjet(na.completion) ? na.completion : null;
        if (comp === null) defauts.push(`net_analysis.completion absent (${court(rendu(na.completion), 200)})`);
        for (const b of BRAS_HK) {
          const a = COMPLETION_ATTENDUE[b];
          const e = comp === null ? undefined : comp[b];
          if (comp !== null && !estObjet(e)) {
            defauts.push(`completion["${b}"] absent`);
            continue;
          }
          if (!estObjet(e)) continue;
          for (const k of ['trajectories', 'completed', 'stopped'] as const) {
            if (!egalEntier(e[k], a[k])) defauts.push(`completion["${b}"].${k} = ${rendu(e[k])}, attendu ${String(a[k])}`);
          }
          if (!proche(e.completion_rate, a.completion_rate)) defauts.push(`completion["${b}"].completion_rate = ${rendu(e.completion_rate)}, attendu ${String(a.completion_rate)}`);
          const stops = Array.isArray(e.stops) ? e.stops.filter(estObjet) : [];
          if (stops.length !== a.stops.length) defauts.push(`completion["${b}"].stops : ${String(stops.length)} entree(s), attendu ${String(a.stops.length)} (${court(rendu(e.stops), 300)})`);
          a.stops.forEach((l, i) => {
            const x = stops[i];
            const ar = ARRETS[l] as Arret;
            const t = TRAJECTOIRES[l];
            if (x === undefined) return;
            const et = `completion["${b}"].stops[${String(i)}] (${l})`;
            if (!egalEntier(x.repetition, t.rep)) defauts.push(`${et}.repetition = ${rendu(x.repetition)}, attendu ${String(t.rep)}`);
            if (x.trajectory_key !== cleDe(s.G.campagne, l)) defauts.push(`${et}.trajectory_key = ${rendu(x.trajectory_key)}`);
            if (!egalEntier(x.period, ar.period)) defauts.push(`${et}.period = ${rendu(x.period)}, attendu ${String(ar.period)}`);
            if (x.cap !== ar.cap) defauts.push(`${et}.cap = ${rendu(x.cap)}, attendu ${ar.cap}`);
            if (!proche(x.cost_usd, ar.cost_usd)) defauts.push(`${et}.cost_usd = ${rendu(x.cost_usd)}, attendu ${String(ar.cost_usd)}`);
            if (!egalEntier(x.corrections, ar.corrections)) defauts.push(`${et}.corrections = ${rendu(x.corrections)}, attendu ${String(ar.corrections)}`);
          });
        }
        const prix = estObjet(na.prices) && Array.isArray(na.prices['HK-T']) ? (na.prices['HK-T'] as unknown[]).filter(estObjet) : [];
        const u = prix.find((x) => x.repetition === 1);
        if (u === undefined || !proche(u.usd, PRIX_U)) defauts.push(`prices["HK-T"] rep 1 (sous plafonds) usd = ${rendu(u?.usd)}, attendu ${String(PRIX_U)} (tarif a paliers, appel par appel)`);
      }
      aucunDefaut(defauts, 'refus-des-plafonds-et-rapport-conformes');
    },
    CASE_TIMEOUT_MS,
  );
});
