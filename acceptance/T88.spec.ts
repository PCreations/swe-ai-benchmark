/**
 * acceptance/T88.spec.ts — suite d'acceptation de la tache T88.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T88.A1 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude` sur trois
 *                      cellules qui portent chacune sa base, deux repetitions,
 *                      `start_period` 13, P13 a P15, avec un manifeste qui
 *                      declare `xl_cells` et `qa_gate` et un faux candidat qui
 *                      casse une clause a la livraison de P14 dans une cellule
 *                      puis la repare au premier tour de correction, aucune
 *                      session ne demarre avant P13, la session de P13 de chaque
 *                      trajectoire part de l'archive de la base de sa cellule, la
 *                      porte de P14 de cette cellule compte exactement deux tours
 *                      et joue les flux de fond, aucune session de P15 de cette
 *                      trajectoire ne demarre avant que la porte de P14 soit
 *                      verte, les trois cellules d'une meme repetition recoivent
 *                      la meme graine de QA et la meme graine de controle a
 *                      chaque periode, et le meme manifeste sans `qa_gate`
 *                      produit `xl_analysis` sans `xl_qa_analysis`
 *   T88.A2 behaviour — sur des donnees fabriquees dont les effets sont connus,
 *                      le rapport retrouve, le cout d'une periode etant la somme
 *                      des jetons de tous ses tours, E1Q = ln(cout A·Q− / cout
 *                      A·Q+) apparie par repetition et E2Q = ln(cout B·Q+ / cout
 *                      A·Q+) par repetition sur P13–P24, chacun compare par t de
 *                      Welch aux dix valeurs de E1 et de E2 de l'experience XL
 *                      lues dans `docs/pilot/experience-reel-2026-11-06-f-
 *                      platform-xl.json`, leurs IC a 95 %, les differences et
 *                      leurs IC a 95 %, les p bruts et ajustes par Holm, et les
 *                      decisions qui en decoulent, tous calcules a la main
 *   T88.A3 behaviour — le rapport donne, par cellule et par periode, le cout de
 *                      livraison verte moyen, minimum et maximum, le cout de la
 *                      seule livraison, la part de ce cout passee en corrections,
 *                      le nombre moyen et maximum de tours, les clauses rouges au
 *                      tour 0 dont les regressions, la note de controle, la note
 *                      de fond, le cout par clause du ticket et le cout annonce
 *                      en dollars de tous les tours, ainsi que, par repetition,
 *                      la pente de ln(jetons par clause) sur les periodes et son
 *                      IC a 95 %
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T88 est une tache d'extension ; son `spec_source` epingle ADR-026 L86-92
 * (docs/specs/T88.md). Le contrat derive :
 *   - d'ADR-026 decision 1 : trois cellules A·Q+, A·Q−, B·Q+ de P13 a P24, la
 *     porte de l'ADR-025 (rapport, flux de fond compris, session neuve par
 *     correction, aucun plafond, note de controle sur une graine jamais
 *     montree) ; les trois cellules d'une repetition partagent la graine de QA
 *     et la graine de controle ;
 *   - d'ADR-026 decision 2 : cout d'une periode = cout de livraison verte,
 *     jetons de la livraison et de toutes ses corrections ;
 *   - d'ADR-026 decision 3 : H1, E1Q = ln(cout A·Q− / cout A·Q+), apparie par
 *     repetition, sur P13–P24, t de Welch bilateral contre les 10 valeurs de E1
 *     de l'experience XL ; H2, E2Q = ln(cout B·Q+ / cout A·Q+), t de Welch
 *     bilateral contre les 10 valeurs de E2 ; Holm sur les deux tests (alpha
 *     global 0,05) ; le signe de E1Q et E2Q eux-memes, avec leur IC ;
 *   - d'ADR-026 decision 4 : criteres secondaires par cellule (tours et part
 *     des corrections, clauses rouges a la livraison, note de controle, cout par
 *     feature, cout au tarif public, note de fond) ;
 *   - des suites PROUVEES dont elle reprend le contrat SANS LE CHANGER :
 *       . acceptance/T82.spec.ts : `start_period`, `arms[i].base = {archive,
 *         sha256}` (archive ustar sans .git), espace restaure depuis la base a
 *         P13, le moteur n'ajoutant ou ne remplacant que des documents sous docs/ ;
 *       . acceptance/T83.spec.ts : champ de manifeste `background`, note de fond
 *         `background.score` de la ligne notee ;
 *       . acceptance/T85.spec.ts : `xl_cells` {A_Qplus, A_Qminus, B_Qplus} ->
 *         nom de bras ; rapport `xl_analysis` ; clauses du ticket ; pente ;
 *       . acceptance/T86.spec.ts : `qa_gate: true` ; table `bench_qa_gate_turns`
 *         (trajectory_key, period_index, turn, red_clauses, commit_sha, tokens,
 *         qa_seed) ; rapport `qa-report.json` ({clauses: [{id, text, steps,
 *         expected, received}]}, `steps` = requetes du protocole, la derniere en
 *         echec) ;
 *       . acceptance/T87.spec.ts : note de controle = ligne notee de
 *         `bench_f_platform_pilot_periods` (seed, commit_sha du dernier tour,
 *         targeted, regressions) ; definitions de `qa_analysis` (cout de
 *         livraison verte, part en corrections, tours, rouges au tour 0 et
 *         regressions, note de controle) ;
 *     et le socle de processus de ces suites (faux `claude` en tete du PATH et
 *     sa garde, PostgreSQL et stockage objet reels, sortie par session d'un
 *     module de derivation, T77 : registre de calibration versionne).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T88 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le code EXISTANT (pilot-conduct :
 * champs `xl_cells` et `qa_gate`, sorties `xl_analysis` et `qa_analysis` ;
 * f-platform-qa-gate, f-platform-qa-report, f-platform-xl-report) pour savoir
 * ou sont les lignes persistees ; aucune valeur attendue n'en est tiree. Les
 * valeurs attendues de A2 et A3 sont calculees A LA MAIN (methode en
 * commentaire a cote de chaque bloc) depuis la table des jetons ecrite
 * ci-dessous et le fichier de l'experience XL.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI (l'implementeur le suit a la lettre)
 *
 * 1. LE MANIFESTE est celui de T85 (trois bras portant chacun sa base et sa
 *    consigne, `xl_cells`, `start_period` 13, `background` "bases/f-platform-
 *    xl") plus `qa_gate: true` (T86). Les deux champs ensemble : chaque periode
 *    de chaque trajectoire de chaque cellule passe la porte de QA de T86 (flux
 *    de fond compris, puisque la campagne porte un fond) puis la note de
 *    controle de T87, de `start_period` a `periods_per_trajectory`, depuis la
 *    base de la cellule. Les bases sont de PETITES archives fabriquees par la
 *    suite (acceptance/fixtures/claude-cli/t88-xl-porte-qa-derive.mjs#
 *    ecrireBase), comme en T85 : A·Q+ et B·Q+ partagent la MEME archive Q+.
 *
 * 2. LE RAPPORT est la sortie JSON (stdout) de `bench pilot-conduct`. Quand le
 *    manifeste declare `xl_cells` ET `qa_gate: true`, il porte une cle de
 *    premier niveau `xl_qa_analysis` ; quand il declare `xl_cells` sans
 *    `qa_gate`, il porte `xl_analysis` (T85) et AUCUN objet `xl_qa_analysis`, a
 *    aucun niveau. (Avec les deux champs, `xl_analysis` et `qa_analysis`
 *    peuvent rester ou non : la suite ne les lit pas.)
 *
 *    xl_qa_analysis: {
 *      alpha: 0.05,
 *      cells: {
 *        "<A_Qplus|A_Qminus|B_Qplus>": {
 *          arm: "<nom du bras>",
 *          trajectories: [ { repetition: r, trajectory_key: "<cle>" }, ... ],
 *          costs: [ { repetition: r, tokens }, ... ],  // cout de livraison verte, P13–P24
 *          periods: [ {                     // une par periode conduite, 13.., dans l'ordre
 *            period: n,                     // nombre (ou "P13")
 *            ticket_clauses: k,             // clauses entrees a n (definition de T85)
 *            cost:                 { mean, min, max },  // cout de livraison verte
 *            delivery_cost:        { mean, min, max },  // jetons du tour 0 seul
 *            cost_per_clause:      { mean, min, max },  // cout / k
 *            correction_share:     { mean, min, max },  // jetons des tours >= 1 / cout
 *            turns:                { mean, min, max },  // nombre de tours (1 + corrections)
 *            red_at_turn0:         { mean, min, max },  // NOMBRE de clauses rouges au tour 0
 *            regressions_at_turn0: { mean, min, max },  // dont regressions (NOMBRE)
 *            control_satisfied:    { mean, min, max },  // note de controle : clauses a 1
 *            control_regressions:  { mean, min, max },  // note de controle : NOMBRE de regressions
 *            background_score:     { mean, min, max },  // note de fond de la ligne notee
 *            cost_usd:             { mean, min, max },  // dollars annonces, TOUS les tours
 *            repetitions: [ { repetition: r,
 *                             tokens, delivery_tokens, correction_tokens, turns,
 *                             red_at_turn0: ["<id>", ...],
 *                             regressions_at_turn0: ["<clause>", ...],
 *                             control: { seed, commit_sha, satisfied, total,
 *                                        regressions: ["<clause>", ...] },
 *                             background_score,
 *                             cost_usd }, ... ]
 *          }, ... ],
 *          slopes: [ { repetition: r, slope, ci95: [lo, hi] }, ... ]
 *        }, ...
 *      },
 *      E1Q: { values: [ { repetition: r, value }, ... ], n, mean, sd,
 *             ci95: [lo, hi],               // IC de la moyenne de E1Q seule (t, n−1 ddl)
 *             reference_mean,               // moyenne des 10 valeurs de E1 de l'experience XL
 *             difference,                   // mean − reference_mean
 *             difference_ci95: [lo, hi],    // IC de Welch de cette difference
 *             t, df, p, p_holm, reject },   // t et ddl de Welch-Satterthwaite
 *      E2Q: { ...meme forme, contre les 10 valeurs de E2 de l'experience XL },
 *      experience_xl: { source: "docs/pilot/experience-reel-2026-11-06-f-platform-xl.json",
 *                       E1: { values: [10 nombres, repetition 1 a 10], mean, sd },
 *                       E2: { values: [10 nombres, repetition 1 a 10], mean, sd } }
 *    }
 *    (E1Q et E2Q peuvent etre null, ou leurs champs null, quand ils ne se
 *    calculent pas : moins de deux repetitions, P13–P24 incompletes ; d'autres
 *    champs peuvent s'ajouter, a tout niveau.)
 *
 *    DEFINITIONS :
 *    - cout de livraison verte d'une periode : somme des jetons (`total`) de
 *      TOUS ses tours persistes (T86 II.2) ; jetons de livraison : ceux du tour
 *      0 ; jetons de correction : ceux des tours >= 1 ; part en corrections, par
 *      repetition : correction_tokens / tokens ; cout d'une trajectoire : somme
 *      sur les periodes conduites de 13 a 24 ;
 *    - cout annonce en dollars d'une periode : somme, sur TOUS ses tours, du
 *      `total_cost_usd` de la sortie JSON de la session `claude -p` du tour ;
 *    - tours, clauses rouges au tour 0 : comme T87 (`red_clauses` a l'entree du
 *      tour 1, [] sans tour 1) ; dont regressions : celles qui sont des clauses
 *      de la source de clauses entrees AVANT la periode (`enters` < n) ;
 *    - note de controle d'une repetition : la ligne notee (T87 II.1) ;
 *      satisfied = nombre de clauses de `targeted` de score 1 ; total = nombre
 *      de clauses de `targeted` ; regressions = `regressions` de la ligne ;
 *      note de fond : `background.score` de la ligne (T83) ;
 *    - E1Q_r = ln(A_Qminus_r / A_Qplus_r) et E2Q_r = ln(B_Qplus_r / A_Qplus_r),
 *      X_r = cout de la trajectoire de la cellule X a la repetition r (MEME r :
 *      apparie) ; reference : pour r = 1..10, `analyse_xl.E1.values` et
 *      `analyse_xl.E2.values` du fichier de l'experience XL (= ln des sommes des
 *      `tokens.total` sur P13..P24 de ses `periodes`, verifie par la suite) ;
 *      Welch : t = (m − m_ref)/√(s²/n + s_ref²/n_ref), ddl de Welch-Satterthwaite
 *      (non entier), p bilateral, difference_ci95 = (m − m_ref) ± t_{0,975;
 *      ddl}·se ; ci95 = m ± t_{0,975; n−1}·s/√n ; sd : ecart-type d'echantillon ;
 *    - Holm sur DEUX hypotheses (H1 : p de E1Q, H2 : p de E2Q) : p(1) <= p(2) ;
 *      ajuste(1) = min(1, 2·p(1)) ; ajuste(2) = min(1, max(ajuste(1), p(2))) ;
 *      reject = p_holm < alpha ;
 *    - pente d'une repetition : moindres carres de y_n = ln(cout_n / k_n) sur
 *      x_n = n, n = 13..24 (12 points), cout_n = cout de livraison verte ; ci95 =
 *      pente ± t_{0,975; 10}·√(SCR/10 / Σ(x−x̄)²).
 *
 * 3. LE FAUX CANDIDAT (module acceptance/fixtures/claude-cli/t88-xl-porte-qa-
 *    derive.mjs) reconnait la cellule (marque `.bench-t88/base.json` de la base
 *    restauree et consigne dans le prompt), le RANG (ordre d'apparition de
 *    l'espace dans la cellule ; PRECONDITION : rang = repetition), la periode
 *    (dernier ticket) et le tour (marque suivie `.bench-t88/etat.json`) ;
 *    photographie l'espace avant d'ecrire (HEAD, fichiers suivis et leurs blobs,
 *    non suivis, `qa-report.json`) ; ecrit l'aiguillage t88-cellule-candidate.mjs (celui de T85 sans readline, IV ; reference de
 *    T74, reference du fond de T83), fidele SAUF selon le plan : aux tours <
 *    `reparation`, une clause privee et/ou le premier module du fond retire ;
 *    rend les jetons et les dollars de la table (ou des valeurs par defaut).
 *
 * 4. LES TROIS EXECUTIONS, en parallele, chacune dans SA base PostgreSQL, SON
 *    seau, SA racine d'espaces ; trois cellules, deux repetitions, start 13 :
 *      G : `qa_gate: true`, P13..P15, plan PORTE (A1) :
 *            A·Q− rep 1, P14 : P1.R8 privee au tour 0, reparee au tour 1 ;
 *            A·Q− rep 2, P14 : premier module du fond retire au tour 0 SEUL
 *            (aucune clause), repare au tour 1 — seuls les flux de fond le voient ;
 *      N : le MEME manifeste sans `qa_gate`, meme plan (A1, temoin) ;
 *      Q : `qa_gate: true`, P13..P24, plan PANNES et table des jetons (A2, A3).
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — G : sortie 0, table des tours ; trois cellules de deux trajectoires,
 *        rang = repetition ; aucune session ni ligne (tour, note) avant P13 ;
 *        par trajectoire, sessions et tours persistes = (13,0) (14,0) [(14,1)
 *        pour A·Q−] (15,0) exactement ; la session de P13 part de la base de sa
 *        cellule (chaque fichier de l'archive suivi avec le meme blob ; aucun
 *        fichier, suivi ou non, hors de l'archive et de docs/) ; chaque session
 *        demarre apres la fin de la precedente, depuis HEAD = commit du tour
 *        precedent, apres au moins un demarrage du code precedent ; A·Q− : P14
 *        compte deux tours, la session de P15 demarre apres un controle du code
 *        repare du tour 1 et part de son commit ; clauses rouges a l'entree du
 *        tour 1 : rep 1 contient P1.R8, rep 2 non vide, et son rapport porte une
 *        sequence de fond (operation `<module>.<verbe>`) ; graines : a chaque
 *        periode et repetition, `qa_seed` (tour 0) et `seed` (ligne notee)
 *        identiques dans les trois cellules, non vides, differentes d'une
 *        repetition a l'autre ; `xl_qa_analysis.cells.<c>` : bras et
 *        trajectoires. N : sortie 0, une session par periode, `xl_analysis`
 *        (cellules nommees), aucun `xl_qa_analysis`.
 *   A2 — Q : PRECONDITIONS de donnees (rang = repetition, tours = plan, jetons
 *        = table, clause privee rouge a l'entree du tour 1) ; `alpha` ; `costs`
 *        de chaque cellule ; E1Q et E2Q (valeurs, n, moyenne, sd, IC,
 *        reference_mean, difference et son IC, t, ddl, p, p_holm, decision) ;
 *        `experience_xl` (source, 10 + 10 valeurs, moyennes, sd).
 *   A3 — Q : par cellule, bras, trajectoires, periodes 13..24 dans l'ordre, et
 *        pour chacune k et les onze mesures {mean,min,max} calculees a la main
 *        depuis la table et les lignes persistees, et le detail par repetition ;
 *        pentes et leurs IC.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS ET DISCRIMINATION (sans eux un cas pourrait etre creux)
 *
 *   - N : A·Q− rep 1 P14 note P1.R8 < 1 ; A·Q− rep 2 P14 a une note de fond < 1
 *     et 1 sur toutes les clauses ciblees (seuls les flux de fond voient la
 *     panne : une porte qui ne les joue pas serait verte au tour 0) ; partout
 *     ailleurs, 1 sur chaque clause et note de fond 1 (la porte peut etre verte).
 *   - Le relais : l'aiguillage de T85 (t85-cellule-candidate.mjs, readline)
 *     perd des reponses sur les flux differentiels de la graine de QA (observe
 *     a l'ecriture : `received: null` a un pas qui change d'un rejeu a l'autre,
 *     le candidat de reference seul passant 10/10) ; une porte jouee contre lui
 *     serait rouge sur un candidat fidele. La suite emploie donc
 *     t88-cellule-candidate.mjs, meme aiguillage sans readline, rejoue par
 *     l'auteur sur 21 couples (periode, graine) sans un echec.
 *   - Graines : elles different d'une repetition a l'autre, sinon « la meme
 *     graine dans les trois cellules » serait creux.
 *   - L'archive liste exactement les fichiers de la base ; Q+ et Q− different.
 *   - Les 10 + 10 valeurs de l'experience XL ecrites ici sont recalculees depuis
 *     les `periodes` du fichier archive et comparees a `analyse_xl` (1e-12).
 *   - Les donnees separent les erreurs que le registre nomme (perturbations de
 *     verification/cases.extensions.lock.json#T88.A2) :
 *       . TOURS DE CORRECTION IGNORES (cout = tour 0 seul) : E1Q = (−0,02853 ;
 *         −0,04659), E2Q = (0,19321 ; 0,21925), p(E2Q) = 0,0595 -> H2 NON
 *         rejetee (avec : 0,0440, rejetee) ;
 *       . E1Q NON APPARIE (rep 1 de A·Q− contre rep 2 de A·Q+, et inversement) :
 *         valeurs (−0,5270 ; 0,4120), p = 0,637 ; E2Q de meme, p = 0,887 ;
 *       . D'AUTRES VALEURS que celles de l'experience XL (p. ex. ln(B/A sur
 *         P13–P24) de l'experience 1, T85 : moyenne 0,7653 ; ou E1 a la place de
 *         E2) : reference_mean, difference, t et p differents ;
 *       . BONFERRONI au lieu de Holm : p ajuste de E2Q = 0,0881 -> NON rejet
 *         (Holm : 0,0440 -> rejet) ; Holm a trois hypotheses : 0,0881.
 *   - Pente sans les corrections : A·Q+ rep 1 0,04955 au lieu de 0,03999.
 *   - Dollars : la table des dollars n'est pas proportionnelle aux jetons (un
 *     terme par tour), et des corrections en portent : omettre les dollars des
 *     corrections change `cost_usd` aux periodes en panne.
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Les bases Q+ et Q− de T84 (la suite fabrique les siennes) ; la qualite du
 *    code a P24 ; le cout au tarif public calcule depuis les jetons ; la
 *    comparaison feature par feature avec l'experience XL ; l'ecart entre note
 *    de controle et porte (criteres non exiges par la carte) ; `TMPDIR` (T89).
 *  • La forme des identifiants rouges des flux de fond (seule leur presence).
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T87.
 *
 * ─────────────────────────────────────────────────────────────────────── VI
 * DUREE
 *
 *   Dominee par les controles de QA, les notes de controle et les rejeux de
 *   fond : Q (6 trajectoires x 12 periodes, un controle complet par tour et une
 *   note par periode), G et N (6 x 3) en parallele. Les trois cas partagent le
 *   meme scenario (execute une fois). Mesure a HEAD (T88 non implementee) :
 *   115 min (6913 s) sur 4 coeurs, charge 8 a 28 ; G et N finissent en ~1 h,
 *   Q domine.
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PROC_TIMEOUT_MS = 9_000_000;
const CASE_TIMEOUT_MS = 10_800_000;
const BUILD_TIMEOUT_MS = 600_000;

const ALPHA = 0.05;
const PERIODE_DE_DEPART = 13;
const DERNIERE_PERIODE_G = 15;
const DERNIERE_PERIODE_Q = 24;
const plage = (a: number, b: number): number[] => Array.from({ length: b - a + 1 }, (_, i) => a + i);
const PERIODES_G = plage(PERIODE_DE_DEPART, DERNIERE_PERIODE_G);
const PERIODES_Q = plage(PERIODE_DE_DEPART, DERNIERE_PERIODE_Q);
const REPETITIONS = [1, 2] as const;
type Rep = (typeof REPETITIONS)[number];

const CELLULES = ['A_Qplus', 'A_Qminus', 'B_Qplus'] as const;
type Cellule = (typeof CELLULES)[number];
const BRAS_DE_LA_CELLULE: Record<Cellule, string> = { A_Qplus: 'A-Qplus', A_Qminus: 'A-Qminus', B_Qplus: 'B-Qplus' };
const CONFIGURATION_DE_LA_CELLULE: Record<Cellule, string> = { A_Qplus: 'cfg-t88-a-qplus', A_Qminus: 'cfg-t88-a-qminus', B_Qplus: 'cfg-t88-b-qplus' };
const BASE_DE_LA_CELLULE: Record<Cellule, 'Qplus' | 'Qminus'> = { A_Qplus: 'Qplus', A_Qminus: 'Qminus', B_Qplus: 'Qplus' };
const CONSIGNE_B: Record<Cellule, boolean> = { A_Qplus: false, A_Qminus: false, B_Qplus: true };

const TABLE_DES_TOURS = 'bench_qa_gate_turns';
const RAPPORT_DE_QA = 'qa-report.json';
const SOURCE_XL = 'docs/pilot/experience-reel-2026-11-06-f-platform-xl.json';

type Json = Record<string, unknown>;
const nn = (n: number): string => String(n).padStart(2, '0');
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const somme = (v: number[]): number => v.reduce((a, x) => a + x, 0);

/* ═══════════════════════════════════════════ PLAN DE G ET N (II.4, A1) */

/** La cellule ou la porte de P14 doit compter deux tours. */
const CELLULE_CASSEE: Cellule = 'A_Qminus';
const PERIODE_CASSEE = 14;
const CLAUSE_CASSEE = 'P1.R8';
const PLAN_G = {
  pannes: {
    [`${CELLULE_CASSEE}|1|${String(PERIODE_CASSEE)}`]: { clause: CLAUSE_CASSEE, module: false, reparation: 1 },
    [`${CELLULE_CASSEE}|2|${String(PERIODE_CASSEE)}`]: { clause: null, module: true, reparation: 1 },
  },
};
/** Tours attendus (G) par trajectoire et periode. */
const toursAttendusG = (c: Cellule, n: number): number[] => (c === CELLULE_CASSEE && n === PERIODE_CASSEE ? [0, 1] : [0]);

/* ═══════════════════════════════════════════ DONNEES FABRIQUEES DE Q (II.4)
 *
 * Jetons du TOUR 0 (livraison) de chaque periode P13..P24, par cellule et
 * repetition. Construction (script de l'auteur, hors depot) :
 *   round(20000 · k_n · a_r · exp(beta_c (n − 13)) · (1 + bruit)), a_1 = 1, a_2 = 1,6 ;
 *   beta = 0,05 (A·Q+), 0,04 (A·Q−), 0,065 (B·Q+) ; bruit = (((7n + 3r + 5s) mod 5) − 2)/100,
 *   s = 0, 1, 2 ; puis A·Q− et B·Q+ mis a l'echelle (tours 0) pour que, corrections
 *   comprises, ln(A·Q−/A·Q+) vaille −0,04 puis −0,075 et ln(B·Q+/A·Q+) 0,188 puis 0,212.
 * SEULE LA TABLE fait foi : toutes les valeurs attendues en sont calculees. */
const JETONS_TOUR_0: Record<Cellule, Record<Rep, number[]>> = {
  A_Qplus: {
    1: [61200, 124891, 133947, 68316, 97712, 78582, 80182, 114661, 116959, 125465, 168170, 137274],
    2: [96000, 205881, 210071, 112651, 153213, 123266, 132178, 179824, 192863, 196729, 263795, 226294],
  },
  A_Qminus: {
    1: [63155, 127597, 135487, 68414, 96879, 77137, 77924, 110323, 111415, 118328, 157026, 126901],
    2: [97295, 206582, 208689, 110797, 149191, 118837, 126160, 169929, 180437, 182222, 241912, 205456],
  },
  B_Qplus: {
    1: [67698, 140239, 152682, 79048, 114771, 93697, 97049, 140878, 145873, 158846, 216131, 179091],
    2: [108991, 237273, 245761, 133783, 184702, 150847, 164197, 226761, 246879, 255633, 347961, 303005],
  },
};
/**
 * PANNES de Q : "<cellule>|<repetition>|<n>" -> clause privee aux tours 0..r−1 et
 * jetons des tours de correction 1..r (r = jetons.length ; le tour r est fidele).
 * P1.R8 (entree a P1) et P14.R1 a P21 sont des REGRESSIONS ; P16.R1, P19.R2 et
 * P14.R1 a P14 sont des clauses NOUVELLES du ticket de leur periode.
 */
const PANNES_Q: Record<string, { clause: string; jetons: number[] }> = {
  'A_Qplus|1|15': { clause: 'P1.R8', jetons: [64000] },
  'A_Qplus|2|21': { clause: 'P14.R1', jetons: [88000, 51000] },
  'A_Qminus|1|16': { clause: 'P16.R1', jetons: [47000] },
  'A_Qminus|2|19': { clause: 'P19.R2', jetons: [73000] },
  'B_Qplus|1|14': { clause: 'P14.R1', jetons: [69000] },
  'B_Qplus|2|23': { clause: 'P1.R8', jetons: [95000, 58000] },
};
/** Entree attendue de chaque clause privee (PRECONDITION contre la source). */
const ENTREE_ATTENDUE: Record<string, number> = { 'P1.R8': 1, 'P14.R1': 14, 'P16.R1': 16, 'P19.R2': 19 };

/** Clauses du ticket P13..P24 (definition de T85). Verifie contre l'instantane de la source. */
const CLAUSES_DU_TICKET: Record<number, number> = { 13: 3, 14: 6, 15: 6, 16: 3, 17: 4, 18: 3, 19: 3, 20: 4, 21: 4, 22: 4, 23: 5, 24: 4 };

const cleDePanne = (c: Cellule, r: number, n: number): string => `${c}|${String(r)}|${String(n)}`;
/** Jetons des tours de la periode, dans l'ordre des tours (table). */
function jetonsDesTours(c: Cellule, r: Rep, n: number): number[] {
  return [JETONS_TOUR_0[c][r][n - PERIODE_DE_DEPART] as number, ...(PANNES_Q[cleDePanne(c, r, n)]?.jetons ?? [])];
}
/**
 * Dollars annonces (`total_cost_usd`) par la session d'un tour : PAS proportionnels
 * aux jetons (un terme fixe par tour). Table passee telle quelle au faux `claude`.
 */
const dollarsDuTour = (jetons: number, tour: number): number => Math.round(jetons * 2.9 + 1300 * (tour + 1)) / 1e6;

/* A2 — couts de livraison verte P13–P24, calcul a la main : somme des jetons de
 * TOUS les tours (table + pannes). Sans les corrections (tour 0 seul) :
 * A·Q+ 1307359 / 2092765, A·Q− 1270586 / 1997507, B·Q+ 1586003 / 2605793. */
const ATTENDU_COUTS: Record<Cellule, Record<Rep, number>> = {
  A_Qplus: { 1: 1371359, 2: 2231765 },
  A_Qminus: { 1: 1317586, 2: 2070507 },
  B_Qplus: { 1: 1655003, 2: 2758793 },
};

/* A2 — EXPERIENCE XL, lue dans docs/pilot/experience-reel-2026-11-06-f-platform-xl.json :
 * `analyse_xl.E1.values` et `analyse_xl.E2.values`, repetitions 1 a 10 ; recalculees par
 * la suite depuis `periodes` (ln des sommes des tokens.total de P13 a P24) a 1e-12 pres. */
const EXPERIENCE_XL = {
  E1: {
    valeurs: [
      -0.41285086842334084, -0.245547511372958, -0.43401111350784854, -0.5144848862066997, -0.3360584145041975,
      -0.4157373037622588, -0.28785128144964606, -0.3497371342114336, -0.2721133368667009, -0.3163316015476984,
    ],
    mean: -0.35847234518527826,
    sd: 0.08421802345509743,
  },
  E2: {
    valeurs: [
      0.344848911481891, 0.23277656091499663, 0.23820844459765222, 0.07617041085625989, 0.46172160192754796,
      0.36655909676888576, 0.21733879248858204, 0.30870998237494846, 0.4380575085047085, 0.21257693651825796,
    ],
    mean: 0.28969682464337304,
    sd: 0.1171808380668807,
  },
};

/* A2 — E1Q, calcul a la main :
 *   E1Q_1 = ln(1317586/1371359) = −0,04000094451967695 ; E1Q_2 = ln(2070507/2231765) = −0,07499924741401816 ;
 *   m = −0,057500095966847554 ; s = |E1Q_1 − E1Q_2|/√2 = 0,024747537306609443 ; n = 2 ;
 *   reference (E1 de l'experience XL) m_ref = −0,35847234518527826, s_ref = 0,08421802345509743, n_ref = 10 ;
 *   v = s²/2, v_ref = s_ref²/10 ; se = √(v + v_ref) = 0,03186672008285991 ;
 *   difference = m − m_ref = 0,3009722492184307 ; t = 9,444720022513835 ;
 *   ddl = (v + v_ref)²/(v²/1 + v_ref²/9) = 6,890090408406398 ;
 *   p = I_{ddl/(ddl+t²)}(ddl/2, 1/2) (beta incomplete regularisee, fraction continue de
 *     Lentz ; recoupee a 1e-15 par integration numerique de la densite) = 3,4421644700034455e−5 ;
 *   t_{0,975; 6,8901} = 2,3722923245682344 ; difference_ci95 = difference ± 2,3723…·se ;
 *   ci95 = m ± t_{0,975;1}·s/√2, t_{0,975;1} = 12,706204736174707. */
const ATTENDU_E1Q = {
  valeurs: [-0.04000094451967695, -0.07499924741401816],
  mean: -0.057500095966847554,
  sd: 0.024747537306609443,
  reference_mean: EXPERIENCE_XL.E1.mean,
  difference: 0.3009722492184307,
  t: 9.444720022513835,
  df: 6.890090408406398,
  p: 0.000034421644700034455,
  p_holm: 0.00006884328940006891,
  ic95: [-0.2798478969639243, 0.16484770503022922] as [number, number],
  difference_ic95: [0.2253750737566977, 0.37656942468016363] as [number, number],
  reject: true,
};
/* A2 — E2Q, calcul a la main :
 *   E2Q_1 = ln(1655003/1371359) = 0,18800060255116224 ; E2Q_2 = ln(2758793/2231765) = 0,21200051299903128 ;
 *   m = 0,20000055777509676 ; s = 0,016970499425558064 ;
 *   reference (E2 de l'experience XL) m_ref = 0,28969682464337304, s_ref = 0,1171808380668807 ;
 *   se = 0,038950401877029264 ; difference = −0,08969626686827628 ; t = −2,302832898912246 ;
 *   ddl = 9,99712792684336 ; p = 0,04404850963651811 ;
 *   t_{0,975; 9,9971} = 2,228225622551639 ; difference_ci95 = difference ± 2,2282…·se.
 * HOLM (2 hypotheses) : p(1) = p_E1Q -> 2·p = 6,884328940006891e−5 ;
 *   p(2) = p_E2Q -> max(6,88e−5 ; 0,04405) = 0,04404850963651811.
 *   Decisions a alpha = 0,05 : H1 rejetee (E1Q > E1 : la base de qualite epargne des
 *   corrections ; E1Q lui-meme reste < 0, son IC contient 0), H2 rejetee (E2Q < E2 ;
 *   E2Q > 0, son IC exclut 0). Bonferroni ne rejetterait pas H2 (0,0881). */
const ATTENDU_E2Q = {
  valeurs: [0.18800060255116224, 0.21200051299903128],
  mean: 0.20000055777509676,
  sd: 0.016970499425558064,
  reference_mean: EXPERIENCE_XL.E2.mean,
  difference: -0.08969626686827628,
  t: -2.302832898912246,
  df: 9.99712792684336,
  p: 0.04404850963651811,
  p_holm: 0.04404850963651811,
  ic95: [0.04752666987485618, 0.35247444567533737] as [number, number],
  difference_ic95: [-0.17648655033935634, -0.0029059833971962212] as [number, number],
  reject: true,
};

/* A3 — PENTES, calcul a la main, par cellule et repetition : x = 13..24,
 *   y = ln(cout de livraison verte_n / k_n) ; x̄ = 18,5 ; Σ(x−x̄)² = 143 ;
 *   pente = Σ(x−x̄)(y−ȳ)/143 ; SCR = Σ residus² ; se = √(SCR/10/143) ;
 *   t_{0,975;10} = 2,228138851986274 ; ic95 = pente ± 2,2281…·se. */
const ATTENDU_PENTES: Record<Cellule, Record<Rep, { pente: number; ic95: [number, number] }>> = {
  A_Qplus: {
    1: { pente: 0.03998882808320944, ic95: [0.018325155326601363, 0.06165250083981752] },
    2: { pente: 0.05955426693964749, ic95: [0.02902678266592392, 0.09008175121337106] },
  },
  A_Qminus: {
    1: { pente: 0.03040485855326353, ic95: [0.0028869288709135917, 0.05792278823561346] },
    2: { pente: 0.041662039359637755, ic95: [0.014680473900392402, 0.06864360481888311] },
  },
  B_Qplus: {
    1: { pente: 0.05195658387040916, ic95: [0.03186374270421733, 0.072049425036601] },
    2: { pente: 0.07653409565735868, ic95: [0.0575375497067669, 0.09553064160795045] },
  },
};

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T85.spec.ts / T86.spec.ts / T87.spec.ts. */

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

function exige(condition: boolean, sain: string, defaut: string): void {
  expect(condition ? sain : court(defaut, 6000)).toBe(sain);
}
function aucunDefaut(defauts: string[], sain: string): void {
  const n = defauts.length;
  exige(n === 0, sain, `${String(n)} DEFAUT(S) : ${defauts.slice(0, 40).join(' || ')}${n > 40 ? ' || …' : ''}`);
}

/** Egalite numerique a tolerance relative (et absolue pres de 0). */
function proche(recu: unknown, attendu: number, tol = 1e-6): boolean {
  return typeof recu === 'number' && Number.isFinite(recu) && Math.abs(recu - attendu) <= tol * Math.max(1, Math.abs(attendu));
}
/** p-valeurs : tolerance relative 1e-5, ou absolue 1e-9. */
function procheP(recu: unknown, attendu: number): boolean {
  return typeof recu === 'number' && Number.isFinite(recu) && Math.abs(recu - attendu) <= Math.max(1e-9, 1e-5 * Math.abs(attendu));
}

/* ════════════════════════════════════ PostgreSQL REEL (ADR-026 L92) */

const RUN = `t88_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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

/** Hors du depot du banc (ADR-022 decision 1, T78.A3) : sous le repertoire temporaire. */
function repertoireJetable(prefixe: string): string {
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t88-${prefixe}-`)));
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

/** Lignes JSON d'une requete `row_to_json` ; [] si la table n'existe pas. */
function lignes<T>(db: string, sql: string): T[] {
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
const sqlLit = (s: string): string => `'${s.replace(/'/g, "''")}'`;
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
  for (const rel of ['dist/index.js', 'dist/cli.js', 'bin/bench.js', 'index.js', 'src/index.ts']) {
    ajouter(`apps/cli:${rel}`, path.join(dir, rel));
  }
  return out;
}

type Tentative = { label: string; argv: string[]; exit: number | null; stdout: string; stderr: string };

/** Comme execFileSync, mais sans bloquer : G, N et Q tournent en parallele. */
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

let BUILD_TENTE = false;
function construireUneFois(tentatives: Tentative[]): void {
  if (BUILD_TENTE) return;
  BUILD_TENTE = true;
  try {
    execFileSync('pnpm', ['build'], { cwd: REPO, encoding: 'utf8', timeout: BUILD_TIMEOUT_MS, maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
    tentatives.push({ label: 'pnpm build', argv: ['pnpm', 'build'], exit: 0, stdout: 'build ok', stderr: '' });
  } catch (e) {
    const err = e as { status?: number | null; stdout?: unknown; stderr?: unknown };
    tentatives.push({ label: 'pnpm build', argv: ['pnpm', 'build'], exit: err.status ?? null, stdout: String(err.stdout ?? ''), stderr: String(err.stderr ?? '') });
  }
}

type AppelCli = { resultat: Json | null; exit: number | null; tentatives: Tentative[] };

async function lancer(sousCommande: string, drapeaux: string[], env: NodeJS.ProcessEnv): Promise<AppelCli> {
  const tentatives: Tentative[] = [];
  let dernierExit: number | null = null;
  const essayer = async (): Promise<Json | null> => {
    for (const c of entreesCli()) {
      const argv = [...c.argv, sousCommande, ...drapeaux];
      const r = await executer(argv, env);
      dernierExit = r.exit;
      const j = jsonDeSortie(r.stdout);
      tentatives.push({ label: c.label, argv, exit: r.exit, stdout: r.stdout, stderr: r.stderr });
      if (j !== null) return j;
    }
    return null;
  };
  const premier = await essayer();
  if (premier !== null) return { resultat: premier, exit: dernierExit, tentatives };
  construireUneFois(tentatives);
  const second = await essayer();
  return { resultat: second, exit: dernierExit, tentatives };
}

function messageEchec(label: string, appel: AppelCli): string {
  return `${label} : ${
    appel.tentatives
      .map((t) => `${t.label} [exit ${String(t.exit)}] ${court(`${t.stdout}${t.stderr}`, 600).split('\n').slice(0, 4).join(' / ')}`)
      .join(' | ') || 'aucune entree candidate dans apps/cli'
  }`;
}

/* ════════════════════════ faux executable claude (reprise T47/.../T87) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't88-xl-porte-qa-derive.mjs');
const AIGUILLAGE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 't88-cellule-candidate.mjs');
const CANDIDAT_REFERENCE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference-candidate.mjs');
const MANIFESTE_T76 = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t76-claude-cli-f-platform-two-arms.json');
const SOURCE_DE_CLAUSES = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference', 'f-platform-clauses.mjs');
const CATALOGUE_DE_FOND = path.join(REPO, 'bases', 'f-platform-xl', 'catalogue.json');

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
  delete env.BENCH_DROP_MODULE;
  delete env.BENCH_TRAFFIC_LOG;
  delete env.BENCH_FAULT_LOCK;
  // T77 : le registre de calibration VERSIONNE s'applique (aucun registre ambiant).
  delete env.BENCH_CALIBRATION_DIR;
  verifierFauxEnTetePath(env);
  return env;
}

const reel = (p: string): string => {
  try {
    return fs.realpathSync(p);
  } catch {
    return p;
  }
};

/* ══════════════════════════════════════════════════════ les bases (II.1) */

interface BaseFabriquee {
  archive: string;
  sha256: string;
  fichiers: string[];
  listeArchive: string[];
  /** chemin -> identifiant de blob git de son contenu. */
  blobs: Map<string, string>;
}

const blobGit = (octets: Buffer): string => createHash('sha1').update(`blob ${String(octets.length)}\0`, 'utf8').update(octets).digest('hex');

function fichiersSous(dir: string, prefixe = ''): string[] {
  const out: string[] = [];
  for (const e of fs.readdirSync(path.join(dir, prefixe), { withFileTypes: true })) {
    const rel = prefixe === '' ? e.name : `${prefixe}/${e.name}`;
    if (e.isDirectory()) out.push(...fichiersSous(dir, rel));
    else if (e.isFile()) out.push(rel);
  }
  return out.sort();
}

function construireBase(qualite: 'Qplus' | 'Qminus', jeton: string, racine: string): BaseFabriquee {
  const dir = path.join(racine, 'fichiers', qualite);
  fs.mkdirSync(dir, { recursive: true });
  const script = `import { ecrireBase } from ${JSON.stringify(new URL(`file://${MODULE_DE_DERIVATION}`).href)};
ecrireBase(${JSON.stringify(qualite)}, ${JSON.stringify(jeton)}, ${JSON.stringify(dir)});`;
  execFileSync('node', ['--input-type=module', '-e', script], { cwd: REPO, stdio: ['ignore', 'pipe', 'pipe'] });
  const fichiers = fichiersSous(dir);
  const archive = path.join(racine, 'archives', `base-${qualite}.tar`);
  fs.mkdirSync(path.dirname(archive), { recursive: true });
  execFileSync('tar', ['--format=ustar', '--owner=0', '--group=0', '--numeric-owner', '--mtime=@0', '-C', dir, '-cf', archive, ...fichiers], {
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  const sha256 = createHash('sha256').update(fs.readFileSync(archive)).digest('hex');
  const listeArchive = execFileSync('tar', ['-tf', archive], { encoding: 'utf8' })
    .split('\n')
    .map((s) => s.trim())
    .filter((s) => s.length > 0 && !s.endsWith('/'))
    .sort();
  const blobs = new Map(fichiers.map((f) => [f, blobGit(fs.readFileSync(path.join(dir, ...f.split('/'))))]));
  return { archive, sha256, fichiers, listeArchive, blobs };
}

/* ══════════════════════════════════════════════════════ journaux du faux */

interface SessionJournal {
  id: string;
  run: string;
  at: number;
  fin: number | null;
  cwd: string;
  bras: 'A' | 'B';
  base: string;
  cellule: string;
  rang: number;
  periode: number;
  tour: number;
  prompt: string;
  head: string | null;
  suivis: { path: string; blob: string }[] | null;
  non_suivis: string[] | null;
  rapport: string | null;
  drop_clause: string;
  module_retire: string | null;
  tokens_total: number;
  cost_usd: number;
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

/** Horodatages des demarrages du `candidate.mjs` ecrit par la session `id`. */
function lancementsDe(etat: string, id: string): number[] {
  const f = path.join(etat, 'lancements', `${id}.log`);
  if (!fs.existsSync(f)) return [];
  return fs
    .readFileSync(f, 'utf8')
    .split('\n')
    .map((l) => Number(l.trim().split(' ')[0]))
    .filter((n) => Number.isFinite(n) && n > 0);
}

function erreursDeDerivation(etat: string): string {
  let out = '';
  for (const r of ['G', 'N', 'Q']) {
    const f = path.join(etat, `derive-log-${r}`, 'errors.log');
    if (fs.existsSync(f)) out += fs.readFileSync(f, 'utf8');
  }
  return out;
}

/* ═════════════════════════════════════════════════ lignes persistees */

interface LigneTour {
  trajectory_key: string;
  period_index: number;
  turn: number;
  red_clauses: unknown;
  commit_sha: string;
  tokens: unknown;
  qa_seed?: unknown;
}
interface Score {
  score?: number;
  satisfied?: number;
  total?: number;
}
interface LigneNotee {
  trajectory_key: string;
  period_index: number;
  configuration_id: string;
  seed: string;
  commit_sha: string;
  workspace_dir: string;
  targeted: Record<string, Score> | null;
  regressions: unknown;
  background?: unknown;
  tokens: unknown;
}
interface LigneTrajectoire {
  trajectory_key: string;
  configuration_id: string;
}

const CATEGORIES = ['input_fresh', 'output', 'cache_read', 'cache_write_5m', 'cache_write_1h', 'cache_write_unresolved'];
/** Total de jetons d'une colonne `tokens` (T86 II.2) : `total`, a defaut la somme des categories. */
function totalJetons(v: unknown): number | null {
  if (estObjet(v) && typeof v.total === 'number') return v.total;
  const entrees = Array.isArray(v) ? v : estObjet(v) ? [v] : [];
  let t = 0;
  let vu = false;
  for (const e of entrees) {
    if (!estObjet(e)) continue;
    for (const c of CATEGORIES) {
      if (typeof e[c] === 'number') {
        t += e[c] as number;
        vu = true;
      }
    }
  }
  return vu ? t : null;
}
function clausesRouges(v: unknown): string[] | null {
  if (!Array.isArray(v)) return null;
  const out: string[] = [];
  for (const x of v) {
    if (typeof x === 'string') out.push(x);
    else if (estObjet(x) && typeof x.id === 'string') out.push(x.id);
    else if (estObjet(x) && typeof x.clause === 'string') out.push(x.clause);
    else return null;
  }
  return [...new Set(out)].sort();
}
const noteDeFond = (l: LigneNotee | undefined): number | null => {
  const b = l?.background;
  return estObjet(b) && typeof b.score === 'number' ? b.score : null;
};
const repetitionDeCle = (t: string): number | null => {
  const m = /--rep(\d+)$/.exec(t);
  return m === null ? null : Number(m[1]);
};
const celluleDeConfiguration = (c: string): Cellule | null => CELLULES.find((x) => CONFIGURATION_DE_LA_CELLULE[x] === c) ?? null;

/* ═══════════════════════════════════════════════════ lecture du rapport (II.2) */

function* objets(v: unknown): Generator<Json> {
  const pile: unknown[] = [v];
  while (pile.length > 0) {
    const x = pile.shift();
    if (estObjet(x)) {
      yield x;
      pile.push(...Object.values(x));
    } else if (Array.isArray(x)) pile.push(...x);
  }
}
function analyse(rapport: Json | null, cle: 'xl_qa_analysis' | 'xl_analysis'): Json | null {
  if (rapport === null) return null;
  if (estObjet(rapport[cle])) return rapport[cle] as Json;
  for (const o of objets(rapport)) if (estObjet(o[cle])) return o[cle] as Json;
  return null;
}
/** Un objet `xl_qa_analysis` existe-t-il, a un niveau quelconque du rapport ? */
function porteXlQa(rapport: Json | null): boolean {
  if (rapport === null) return false;
  for (const o of objets(rapport)) if ('xl_qa_analysis' in o && o.xl_qa_analysis !== undefined && o.xl_qa_analysis !== null) return true;
  return false;
}
function indexDePeriode(v: unknown): number | null {
  if (typeof v === 'number' && Number.isInteger(v)) return v;
  if (typeof v === 'string') {
    const m = /^P?(\d{1,2})$/i.exec(v.trim());
    if (m !== null) return Number(m[1]);
  }
  return null;
}
const liste = (v: unknown): Json[] => (Array.isArray(v) ? v.filter(estObjet) : []);
const parRepetition = (v: unknown, r: number): Json | undefined => liste(v).find((e) => e.repetition === r);
const idsTries = (v: unknown): string[] | null =>
  Array.isArray(v) ? v.map((x) => (estObjet(x) ? String(x.clause ?? x.id) : String(x))).sort() : null;

function defautsStat(etiquette: string, recu: unknown, attendu: { mean: number; min: number; max: number }, tol = 1e-9): string[] {
  if (!estObjet(recu)) return [`${etiquette} : absent (${court(rendu(recu), 120)}), attendu ${rendu(attendu)}`];
  const d: string[] = [];
  for (const k of ['mean', 'min', 'max'] as const) {
    if (!proche(recu[k], attendu[k], tol)) d.push(`${etiquette}.${k} = ${rendu(recu[k])}, attendu ${String(attendu[k])}`);
  }
  return d;
}
function defautsIntervalle(etiquette: string, recu: unknown, attendu: [number, number], tol = 1e-6): string[] {
  if (!Array.isArray(recu) || recu.length !== 2 || !proche(recu[0], attendu[0], tol) || !proche(recu[1], attendu[1], tol)) {
    return [`${etiquette} = ${court(rendu(recu), 160)}, attendu ${rendu(attendu)}`];
  }
  return [];
}
const stat = (v: number[]): { mean: number; min: number; max: number } => ({
  mean: v.reduce((a, b) => a + b, 0) / v.length,
  min: Math.min(...v),
  max: Math.max(...v),
});

/* ══════════════════════════════════════════════ le scenario (II.4), une fois */

interface Trajectoire {
  cle: string;
  cellule: Cellule;
  repetition: number;
  espace: string | null;
}
interface Execution {
  etiquette: 'G' | 'N' | 'Q';
  db: string;
  campagne: string;
  appel: AppelCli;
  trajectoires: Trajectoire[];
  tours: LigneTour[];
  toursPresents: boolean;
  notees: LigneNotee[];
  sessions: SessionJournal[];
}
interface Scenario {
  preconditions: string[];
  etat: string;
  consigne: string;
  entrees: Map<string, number>;
  bases: Record<'Qplus' | 'Qminus', BaseFabriquee>;
  G: Execution;
  N: Execution;
  Q: Execution;
}

let SCENARIO: Promise<Scenario> | null = null;
function scenario(): Promise<Scenario> {
  if (SCENARIO === null) SCENARIO = construireScenario();
  return SCENARIO;
}

async function construireScenario(): Promise<Scenario> {
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, AIGUILLAGE, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN, SOURCE_DE_CLAUSES, CATALOGUE_DE_FOND]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const preconditions: string[] = [];
  const etat = repertoireJetable('etat');
  const jeton = randomUUID();
  const seau = (s: string): string => `bench-${RUN}-${s}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);

  /* ── la source de clauses : entree de chaque clause, k_n (II.2) ── */
  const code = `import(${JSON.stringify(`file://${SOURCE_DE_CLAUSES}`)}).then((m) => process.stdout.write(JSON.stringify(m.PLATFORM_CLAUSES.map((c) => [c.id, c.enters]))))`;
  const paires = JSON.parse(execFileSync('node', ['--input-type=module', '-e', code], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 })) as [string, unknown][];
  const entrees = new Map<string, number>();
  for (const [id, e] of paires) {
    const n = indexDePeriode(e);
    if (n !== null) entrees.set(id, n);
  }
  for (const n of PERIODES_Q) {
    const k = [...entrees.values()].filter((e) => e === n).length;
    if (k !== CLAUSES_DU_TICKET[n]) preconditions.push(`PRECONDITION clauses du ticket P${nn(n)} : ${String(k)} dans la source, ${String(CLAUSES_DU_TICKET[n])} ecrites ici`);
  }
  for (const [cle, p] of Object.entries(PANNES_Q)) {
    if (entrees.get(p.clause) !== ENTREE_ATTENDUE[p.clause]) preconditions.push(`PRECONDITION panne ${cle} : ${p.clause} entre a ${rendu(entrees.get(p.clause))}, attendu P${String(ENTREE_ATTENDUE[p.clause])}`);
  }
  if (entrees.get(CLAUSE_CASSEE) !== 1) preconditions.push(`PRECONDITION ${CLAUSE_CASSEE} n'entre pas a P1`);

  /* ── l'experience XL, recalculee depuis le fichier archive (IV) ── */
  try {
    const x = JSON.parse(fs.readFileSync(path.join(REPO, SOURCE_XL), 'utf8')) as {
      analyse_xl: { E1: { values: { repetition: number; value: number }[] }; E2: { values: { repetition: number; value: number }[] } };
      periodes: { arm: string; repetition: number; period_index: number; tokens: { total: number } }[];
    };
    for (let r = 1; r <= 10; r += 1) {
      const s = (bras: string): number => x.periodes.filter((p) => p.arm === bras && p.repetition === r && p.period_index >= 13 && p.period_index <= 24).reduce((a, p) => a + p.tokens.total, 0);
      const e1 = Math.log(s('A-Qminus') / s('A-Qplus'));
      const e2 = Math.log(s('B-Qplus') / s('A-Qplus'));
      const f1 = x.analyse_xl.E1.values.find((v) => v.repetition === r)?.value;
      const f2 = x.analyse_xl.E2.values.find((v) => v.repetition === r)?.value;
      const a1 = EXPERIENCE_XL.E1.valeurs[r - 1] as number;
      const a2 = EXPERIENCE_XL.E2.valeurs[r - 1] as number;
      if (!proche(e1, a1, 1e-12) || !proche(f1, a1, 1e-12) || !proche(e2, a2, 1e-12) || !proche(f2, a2, 1e-12)) {
        preconditions.push(`PRECONDITION experience XL rep ${String(r)} : E1 ${String(e1)} (periodes) / ${String(f1)} (analyse_xl), E2 ${String(e2)} / ${String(f2)}, ecrits ici ${String(a1)} / ${String(a2)}`);
      }
    }
  } catch (e) {
    preconditions.push(`PRECONDITION fichier de l'experience XL illisible : ${String(e)}`);
  }
  /* ── coherence interne des valeurs ecrites a la main ── */
  for (const c of CELLULES) {
    for (const r of REPETITIONS) {
      const t = somme(PERIODES_Q.map((n) => somme(jetonsDesTours(c, r, n))));
      if (t !== ATTENDU_COUTS[c][r]) preconditions.push(`PRECONDITION table ${c} rep ${String(r)} : cout ${String(t)}, ecrit ${String(ATTENDU_COUTS[c][r])}`);
    }
  }

  /* ── les bases (II.1) ── */
  const bases = { Qplus: construireBase('Qplus', jeton, etat), Qminus: construireBase('Qminus', jeton, etat) };
  for (const q of ['Qplus', 'Qminus'] as const) {
    if (rendu(bases[q].listeArchive) !== rendu(bases[q].fichiers)) preconditions.push(`PRECONDITION archive ${q} : ${rendu(bases[q].listeArchive)}`);
    if (bases[q].fichiers.some((f) => f.startsWith('docs/'))) preconditions.push(`PRECONDITION base ${q} : un fichier sous docs/`);
  }
  if (bases.Qplus.sha256 === bases.Qminus.sha256) preconditions.push('PRECONDITION les bases Q+ et Q− ne se distinguent pas');

  /* ── les manifestes (II.1) ── */
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const brasT76 = (brut.arms ?? []) as { arm: string; method_instruction: string | null }[];
  const consigne = brasT76.find((b) => b.arm === 'B')?.method_instruction ?? '';
  if (consigne === '') preconditions.push('PRECONDITION le manifeste de T76 ne porte pas de consigne du bras B');
  const manifeste = (fichier: string, groupe: string, derniere: number, porte: boolean): string => {
    const m: Json = {
      schema: 'bench.pilot.manifest/1',
      corpus: {
        groups: [
          {
            source_parent_project_id: `PRJ-PILOT-T88-${groupe}-F-PLATFORM-XL`,
            source_scenario_id: 'F-PLATFORM',
            clone_instance_ids: [`PRJ-PILOT-T88-${groupe}-F-PLATFORM-XL-clone-1`],
          },
        ],
      },
      model: brut.model,
      price: brut.price,
      exposure: brut.exposure,
      budget: brut.budget,
      configurations: CELLULES.map((c) => CONFIGURATION_DE_LA_CELLULE[c]),
      repetitions: REPETITIONS.length,
      periods_per_trajectory: derniere,
      start_period: PERIODE_DE_DEPART,
      background: 'bases/f-platform-xl',
      arms: CELLULES.map((c) => ({
        arm: BRAS_DE_LA_CELLULE[c],
        configuration: CONFIGURATION_DE_LA_CELLULE[c],
        label: c,
        method_instruction: CONSIGNE_B[c] ? consigne : null,
        base: { archive: bases[BASE_DE_LA_CELLULE[c]].archive, sha256: bases[BASE_DE_LA_CELLULE[c]].sha256 },
      })),
      xl_cells: Object.fromEntries(CELLULES.map((c) => [c, BRAS_DE_LA_CELLULE[c]])),
      ...(porte ? { qa_gate: true } : {}),
    };
    const f = path.join(etat, fichier);
    fs.writeFileSync(f, JSON.stringify(m, null, 2));
    return f;
  };
  // G et N : LE MEME manifeste, au champ `qa_gate` pres.
  const manifesteG = manifeste('manifest-t88-g-porte.json', 'G', DERNIERE_PERIODE_G, true);
  const manifesteN = manifeste('manifest-t88-n-sans-porte.json', 'G', DERNIERE_PERIODE_G, false);
  const manifesteQ = manifeste('manifest-t88-q-porte.json', 'Q', DERNIERE_PERIODE_Q, true);

  const tableDesJetons: Record<string, number> = {};
  const tableDesDollars: Record<string, number> = {};
  for (const c of CELLULES) {
    for (const r of REPETITIONS) {
      for (const n of PERIODES_Q) {
        jetonsDesTours(c, r, n).forEach((j, k) => {
          tableDesJetons[`${c}|${String(r)}|${String(n)}|${String(k)}`] = j;
          tableDesDollars[`${c}|${String(r)}|${String(n)}|${String(k)}`] = dollarsDuTour(j, k);
        });
      }
    }
  }
  const planQ = { pannes: Object.fromEntries(Object.entries(PANNES_Q).map(([c, p]) => [c, { clause: p.clause, module: false, reparation: p.jetons.length }])) };

  const conduire = async (etiquette: 'G' | 'N' | 'Q', fichier: string, plan: Json, jetons: Record<string, number>, dollars: Record<string, number>): Promise<Execution> => {
    const db = creerBase(etiquette.toLowerCase());
    const campagne = `t88-${etiquette.toLowerCase()}-${RUN}-${randomUUID()}`;
    const env = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, `derive-log-${etiquette}`),
      BENCH_FAKE_CLAUDE_T88_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_T88_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T88_INSTRUCTION: consigne,
      BENCH_FAKE_CLAUDE_T88_PLAN: JSON.stringify(plan),
      BENCH_FAKE_CLAUDE_T88_TOKENS: JSON.stringify(jetons),
      BENCH_FAKE_CLAUDE_T88_COSTS: JSON.stringify(dollars),
    });
    const appel = await lancer(
      'pilot-conduct',
      [
        fichier,
        '--campaign-id', campagne,
        '--postgres-database', db,
        '--s3-bucket', seau(etiquette),
        '--mode', 'recorded',
        '--provider', 'claude-cli',
        '--live',
        '--candidate-workspace-root', repertoireJetable(`ws-${etiquette.toLowerCase()}`),
      ],
      env,
    );
    const notees = lignes<LigneNotee>(db, 'SELECT row_to_json(t) FROM bench_f_platform_pilot_periods t ORDER BY t.trajectory_key, t.period_index');
    const compilees = lignes<LigneTrajectoire>(
      db,
      `SELECT row_to_json(t) FROM (SELECT trajectory_key, configuration_id FROM bench_pilot_conduct_trajectories
         WHERE campaign_id = ${sqlLit(campagne)} ORDER BY trajectory_key) t`,
    );
    const trajectoires: Trajectoire[] = [];
    for (const t of compilees) {
      const c = celluleDeConfiguration(t.configuration_id);
      const r = repetitionDeCle(t.trajectory_key);
      if (c === null || r === null) continue;
      const l = notees.find((x) => x.trajectory_key === t.trajectory_key);
      trajectoires.push({ cle: t.trajectory_key, cellule: c, repetition: r, espace: l === undefined ? null : reel(l.workspace_dir) });
    }
    trajectoires.sort((a, b) => (a.cellule === b.cellule ? a.repetition - b.repetition : CELLULES.indexOf(a.cellule) - CELLULES.indexOf(b.cellule)));
    return {
      etiquette,
      db,
      campagne,
      appel,
      trajectoires,
      tours: tableExiste(db, TABLE_DES_TOURS) ? lignes<LigneTour>(db, `SELECT row_to_json(t) FROM ${TABLE_DES_TOURS} t ORDER BY t.trajectory_key, t.period_index, t.turn`) : [],
      toursPresents: tableExiste(db, TABLE_DES_TOURS),
      notees,
      sessions: [],
    };
  };

  // Construire une fois AVANT de lancer les trois executions en parallele.
  if (!entreesCli().some((c) => c.label === 'apps/cli:bin' && fs.existsSync(c.argv[0] as string))) construireUneFois([]);
  const [G, N, Q] = await Promise.all([
    conduire('G', manifesteG, PLAN_G, {}, {}),
    conduire('N', manifesteN, PLAN_G, {}, {}),
    conduire('Q', manifesteQ, planQ, tableDesJetons, tableDesDollars),
  ]);
  const journaux = lireSessions(etat);
  G.sessions = journaux.filter((s) => s.run === 'G');
  N.sessions = journaux.filter((s) => s.run === 'N');
  Q.sessions = journaux.filter((s) => s.run === 'Q');

  /* ── preconditions sur le temoin N (IV) ── */
  if (N.appel.resultat === null || N.appel.exit !== 0) preconditions.push(`PRECONDITION ${messageEchec('pilot-conduct N (sans qa_gate)', N.appel)}`);
  for (const t of N.trajectoires) {
    for (const n of PERIODES_G) {
      const et = `PRECONDITION N ${t.cellule} rep ${String(t.repetition)} P${nn(n)}`;
      const l = N.notees.find((x) => x.trajectory_key === t.cle && x.period_index === n);
      if (l === undefined) {
        preconditions.push(`${et} : aucune ligne notee`);
        continue;
      }
      const cibles = Object.entries(l.targeted ?? {});
      const pasA1 = cibles.filter(([, v]) => v.score !== 1).map(([k]) => k);
      const fond = noteDeFond(l);
      const casse = t.cellule === CELLULE_CASSEE && n === PERIODE_CASSEE;
      if (casse && t.repetition === 1) {
        if (!pasA1.includes(CLAUSE_CASSEE)) preconditions.push(`${et} : ${CLAUSE_CASSEE} notee 1 (${rendu(l.targeted?.[CLAUSE_CASSEE])}), attendu < 1 (le candidat casse la clause)`);
      } else if (casse && t.repetition === 2) {
        if (fond === null || !(fond < 1)) preconditions.push(`${et} : note de fond ${rendu(fond)}, attendu < 1 (module de fond retire)`);
        if (cibles.length === 0 || pasA1.length > 0) preconditions.push(`${et} : clauses ciblees < 1 ${rendu(pasA1)} : seuls les flux de fond doivent voir la panne`);
      } else if (cibles.length === 0 || pasA1.length > 0 || fond !== 1) {
        preconditions.push(`${et} : candidat non fidele (clauses < 1 ${rendu(pasA1)}, note de fond ${rendu(fond)})`);
      }
    }
  }
  if (consigne !== '') {
    for (const s of journaux) if (s.prompt.includes(consigne) !== (s.bras === 'B')) preconditions.push(`PRECONDITION ${s.run} P${nn(s.periode)} : consigne mal placee`);
  }
  const erreurs = erreursDeDerivation(etat);
  if (erreurs !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);
  return { preconditions, etat, consigne, entrees, bases, G, N, Q };
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'source-de-clauses-experience-xl-bases-table-et-temoin-prets');
}

/* ─────────────────────────────── lecture du scenario par trajectoire */

/** Defauts de l'execution : sortie, rapport, trajectoires compilees, rang = repetition, table des tours. */
function defautsDExecution(x: Execution, porte: boolean): string[] {
  const d: string[] = [];
  if (x.appel.resultat === null || x.appel.exit !== 0) d.push(`${x.etiquette} : ${messageEchec(`pilot-conduct ${x.etiquette}`, x.appel)}`);
  if (porte && !x.toursPresents) d.push(`${x.etiquette} : table ${TABLE_DES_TOURS} absente (porte de QA de T86)`);
  for (const c of CELLULES) {
    const reps = x.trajectoires.filter((t) => t.cellule === c).map((t) => t.repetition);
    if (rendu(reps) !== rendu([...REPETITIONS])) d.push(`${x.etiquette} cellule ${c} : trajectoires compilees de repetitions ${rendu(reps)}, attendu [1,2]`);
  }
  for (const t of x.trajectoires) {
    const ses = sessionsDe(x, t);
    const rangs = [...new Set(ses.map((s) => s.rang))];
    const cellules = [...new Set(ses.map((s) => s.cellule))];
    if (rendu(rangs) !== rendu([t.repetition]) || rendu(cellules) !== rendu([t.cellule])) {
      d.push(`PRECONDITION ${x.etiquette} ${t.cellule} rep ${String(t.repetition)} : le faux claude y a vu cellule(s) ${rendu(cellules)} et rang(s) ${rendu(rangs)}`);
    }
  }
  return d;
}
const toursDe = (x: Execution, cle: string, n: number): LigneTour[] =>
  x.tours.filter((l) => l.trajectory_key === cle && l.period_index === n).sort((a, b) => a.turn - b.turn);
const noteeDe = (x: Execution, cle: string, n: number): LigneNotee | undefined => x.notees.find((l) => l.trajectory_key === cle && l.period_index === n);
const sessionsDe = (x: Execution, t: Trajectoire): SessionJournal[] =>
  x.sessions.filter((s) => t.espace !== null && reel(s.cwd) === t.espace).sort((a, b) => a.at - b.at);

/** Clauses rouges au tour 0 (II.2) : `red_clauses` a l'entree du tour 1, [] sans tour 1 ; null si illisible. */
function rougesAuTour0(x: Execution, cle: string, n: number): string[] | null {
  const t1 = toursDe(x, cle, n).find((l) => l.turn === 1);
  return t1 === undefined ? [] : clausesRouges(t1.red_clauses);
}

/** PRECONDITIONS de donnees de Q (II.4) : tours persistes = plan ; jetons = table ; clause privee rouge. */
function defautsDeDonnees(s: Scenario): string[] {
  const d: string[] = [];
  if (!s.Q.toursPresents) return d; // deja nomme par defautsDExecution
  for (const t of s.Q.trajectoires) {
    for (const n of PERIODES_Q) {
      const attendus = jetonsDesTours(t.cellule, t.repetition as Rep, n);
      const tours = toursDe(s.Q, t.cle, n);
      const vus = tours.map((l) => l.turn);
      const jetons = tours.map((l) => totalJetons(l.tokens));
      if (rendu(vus) !== rendu(attendus.map((_, k) => k)) || rendu(jetons) !== rendu(attendus)) {
        d.push(`PRECONDITION Q ${t.cellule} rep ${String(t.repetition)} P${nn(n)} : tours persistes ${rendu(vus)} de jetons ${rendu(jetons)}, attendu ${rendu(attendus)}`);
      }
      const panne = PANNES_Q[cleDePanne(t.cellule, t.repetition, n)];
      if (panne !== undefined && tours.length > 1) {
        const r = rougesAuTour0(s.Q, t.cle, n);
        if (r === null || !r.includes(panne.clause)) d.push(`PRECONDITION Q ${t.cellule} rep ${String(t.repetition)} P${nn(n)} : clauses rouges a l'entree du tour 1 ${rendu(r)}, attendu un tableau contenant ${panne.clause}`);
      }
    }
  }
  return d;
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T88 — l experience F-PLATFORM-XL sous porte de QA', () => {
  test(
    'T88.A1 — trois cellules a base, deux repetitions, P13 a P15, xl_cells et qa_gate : rien avant P13, P13 part de la base, la porte de P14 de A·Q− compte deux tours et joue les flux de fond, P15 attend le vert, memes graines par repetition ; sans qa_gate, xl_analysis sans xl_qa_analysis',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [...defautsDExecution(s.G, true), ...defautsDExecution(s.N, false)];

      // 1. Rien avant P13 (sessions du faux claude, tours persistes, lignes notees).
      const avant = s.G.sessions.filter((x) => x.periode < PERIODE_DE_DEPART);
      if (avant.length > 0) defauts.push(`G : ${String(avant.length)} session(s) avant P13 (periodes ${rendu([...new Set(avant.map((x) => x.periode))])})`);
      const lignesAvant = [...s.G.tours, ...s.G.notees].filter((l) => l.period_index < PERIODE_DE_DEPART);
      if (lignesAvant.length > 0) defauts.push(`G : ${String(lignesAvant.length)} ligne(s) persistee(s) avant P13`);

      for (const t of s.G.trajectoires) {
        const et = `G ${t.cellule} rep ${String(t.repetition)}`;
        const ses = sessionsDe(s.G, t);
        // 2. Sessions et tours persistes par periode.
        for (const n of PERIODES_G) {
          const attendus = toursAttendusG(t.cellule, n);
          const vus = ses.filter((x) => x.periode === n).map((x) => x.tour);
          if (rendu(vus) !== rendu(attendus)) defauts.push(`${et} P${nn(n)} : sessions aux tours ${rendu(vus)}, attendu ${rendu(attendus)}`);
          const persistes = toursDe(s.G, t.cle, n).map((l) => l.turn);
          if (s.G.toursPresents && rendu(persistes) !== rendu(attendus)) defauts.push(`${et} P${nn(n)} : tours persistes ${rendu(persistes)}, attendu ${rendu(attendus)}`);
        }
        if (ses.length === 0) {
          defauts.push(`${et} : aucune session du faux claude`);
          continue;
        }
        // 3. La session de P13 part de l'archive de la base de la cellule.
        const premiere = ses[0] as SessionJournal;
        const base = s.bases[BASE_DE_LA_CELLULE[t.cellule]];
        if (premiere.periode !== PERIODE_DE_DEPART || premiere.tour !== 0) defauts.push(`${et} : premiere session a P${nn(premiere.periode)} tour ${String(premiere.tour)}, attendu P13 tour 0`);
        else if (premiere.suivis === null || premiere.non_suivis === null) defauts.push(`${et} P13 : espace de depart illisible (git)`);
        else {
          const suivis = new Map(premiere.suivis.map((e) => [e.path, e.blob]));
          const manquants = base.fichiers.filter((f) => suivis.get(f) !== base.blobs.get(f));
          if (manquants.length > 0) defauts.push(`${et} P13 : ${String(manquants.length)} fichier(s) de la base absent(s), non suivi(s) ou modifie(s) au depart (${rendu(manquants.slice(0, 6))})`);
          const etrangers = [...premiere.suivis.map((e) => e.path), ...premiere.non_suivis].filter((p) => !base.blobs.has(p) && !p.startsWith('docs/'));
          if (etrangers.length > 0) defauts.push(`${et} P13 : fichier(s) hors de l'archive de la base et de docs/ au depart ${rendu(etrangers.slice(0, 6))}`);
        }
        // 4. Enchainement : apres la fin de la precedente, depuis HEAD = commit du tour precedent,
        //    apres au moins un demarrage du code precedent (un controle l'a execute).
        for (let i = 1; i < ses.length; i += 1) {
          const p = ses[i - 1] as SessionJournal;
          const x = ses[i] as SessionJournal;
          const ex = `${et} P${nn(x.periode)} tour ${String(x.tour)}`;
          if (p.fin === null || x.at < p.fin) defauts.push(`${ex} : demarree avant la fin de la session P${nn(p.periode)} tour ${String(p.tour)}`);
          const controles = lancementsDe(s.etat, p.id).filter((h) => p.fin !== null && h >= p.fin && h <= x.at);
          if (controles.length === 0) defauts.push(`${ex} : demarree sans qu'aucun controle ait execute le code de P${nn(p.periode)} tour ${String(p.tour)}`);
          const lp = toursDe(s.G, t.cle, p.periode).find((l) => l.turn === p.tour);
          if (lp !== undefined && x.head !== lp.commit_sha) defauts.push(`${ex} : part de HEAD ${rendu(x.head)}, attendu le commit du tour P${nn(p.periode)}#${String(p.tour)} ${lp.commit_sha}`);
        }
        // 5. La cellule cassee : deux tours a P14, P15 apres la porte verte, flux de fond joues.
        if (t.cellule === CELLULE_CASSEE) {
          const s14 = ses.filter((x) => x.periode === PERIODE_CASSEE);
          const t1 = s14.find((x) => x.tour === 1);
          const s15 = ses.find((x) => x.periode === PERIODE_CASSEE + 1);
          const l1 = toursDe(s.G, t.cle, PERIODE_CASSEE).find((l) => l.turn === 1);
          if (t1 === undefined || s15 === undefined) defauts.push(`${et} : session du tour 1 de P14 ou de P15 absente`);
          else {
            if (t1.drop_clause !== '' || t1.module_retire !== null) defauts.push(`PRECONDITION ${et} P14 tour 1 : le candidat n'est pas repare`);
            const verts = lancementsDe(s.etat, t1.id).filter((h) => t1.fin !== null && h >= t1.fin && h <= s15.at);
            if (verts.length === 0) defauts.push(`${et} P15 : demarree avant tout controle du code repare du tour 1 de P14`);
            if (l1 !== undefined && s15.head !== l1.commit_sha) defauts.push(`${et} P15 : part de HEAD ${rendu(s15.head)}, attendu le commit du tour 1 de P14 ${l1.commit_sha} (porte verte)`);
          }
          const rouges = l1 === undefined ? null : clausesRouges(l1.red_clauses);
          if (l1 !== undefined) {
            if (rouges === null || rouges.length === 0) defauts.push(`${et} P14 tour 1 : clauses rouges a l'entree ${rendu(l1.red_clauses)}, attendu un tableau non vide`);
            else if (t.repetition === 1 && !rouges.includes(CLAUSE_CASSEE)) defauts.push(`${et} P14 tour 1 : clauses rouges a l'entree ${rendu(rouges)}, attendu un tableau contenant ${CLAUSE_CASSEE}`);
          }
          if (t.repetition === 2 && t1 !== undefined) {
            // Seuls les flux de fond voient cette panne : le rapport du tour 1 doit en porter une sequence.
            let entrees: Json[] = [];
            try {
              const j = t1.rapport === null ? null : (JSON.parse(t1.rapport) as unknown);
              entrees = estObjet(j) ? liste(j.clauses) : [];
            } catch {
              entrees = [];
            }
            const deFond = entrees.filter((e) => {
              const pas = liste(e.steps);
              const dernier = pas[pas.length - 1];
              return dernier !== undefined && typeof dernier.op === 'string' && dernier.op.includes('.');
            });
            if (t1.rapport === null) defauts.push(`${et} P14 tour 1 : aucun ${RAPPORT_DE_QA} au demarrage (la porte n'a pas joue les flux de fond)`);
            else if (deFond.length === 0) defauts.push(`${et} P14 tour 1 : ${RAPPORT_DE_QA} sans sequence de fond (operation <module>.<verbe>) : ${court(t1.rapport, 300)}`);
          }
        }
      }

      // 6. Graines : les trois cellules d'une repetition partagent graine de QA et graine de controle.
      for (const n of PERIODES_G) {
        const graines: Record<number, { qa: string[]; ctl: string[] }> = {};
        for (const r of REPETITIONS) {
          const trajs = s.G.trajectoires.filter((t) => t.repetition === r);
          const qa = trajs.map((t) => toursDe(s.G, t.cle, n).find((l) => l.turn === 0)?.qa_seed).map((g) => (typeof g === 'string' ? g : ''));
          const ctl = trajs.map((t) => noteeDe(s.G, t.cle, n)?.seed).map((g) => (typeof g === 'string' ? g : ''));
          graines[r] = { qa, ctl };
          const et = `G rep ${String(r)} P${nn(n)}`;
          if (trajs.length !== CELLULES.length) continue; // deja nomme
          if (qa.some((g) => g === '') || new Set(qa).size !== 1) defauts.push(`${et} : graines de QA des trois cellules ${rendu(qa)}, attendu une meme graine non vide`);
          if (ctl.some((g) => g === '') || new Set(ctl).size !== 1) defauts.push(`${et} : graines de controle des trois cellules ${rendu(ctl)}, attendu une meme graine non vide`);
        }
        const g1 = graines[1];
        const g2 = graines[2];
        if (g1 !== undefined && g2 !== undefined && g1.qa[0] !== '' && g1.qa[0] === g2.qa[0]) defauts.push(`DISCRIMINATION G P${nn(n)} : meme graine de QA pour les deux repetitions (${rendu(g1.qa[0])})`);
        if (g1 !== undefined && g2 !== undefined && g1.ctl[0] !== '' && g1.ctl[0] === g2.ctl[0]) defauts.push(`DISCRIMINATION G P${nn(n)} : meme graine de controle pour les deux repetitions (${rendu(g1.ctl[0])})`);
      }

      // 7. Le rapport de G porte xl_qa_analysis, qui identifie chaque cellule.
      const xq = analyse(s.G.appel.resultat, 'xl_qa_analysis');
      if (xq === null) defauts.push(`G (xl_cells + qa_gate) : aucune analyse xl_qa_analysis (cles de premier niveau ${rendu(Object.keys(s.G.appel.resultat ?? {}))})`);
      else defauts.push(...defautsCellulesNommees('G xl_qa_analysis', xq, s.G));

      // 8. Le meme manifeste sans qa_gate : une session par periode, xl_analysis, aucun xl_qa_analysis.
      for (const t of s.N.trajectoires) {
        const periodes = sessionsDe(s.N, t).map((x) => x.periode);
        if (rendu(periodes) !== rendu(PERIODES_G)) defauts.push(`N ${t.cellule} rep ${String(t.repetition)} : sessions aux periodes ${rendu(periodes)}, attendu une par periode ${rendu(PERIODES_G)}`);
      }
      const xn = analyse(s.N.appel.resultat, 'xl_analysis');
      if (xn === null) defauts.push(`N (xl_cells sans qa_gate) : aucune analyse xl_analysis (cles de premier niveau ${rendu(Object.keys(s.N.appel.resultat ?? {}))})`);
      else defauts.push(...defautsCellulesNommees('N xl_analysis', xn, s.N));
      if (porteXlQa(s.N.appel.resultat)) defauts.push('N (xl_cells sans qa_gate) : le rapport porte xl_qa_analysis');
      aucunDefaut(defauts, 'porte-de-qa-dans-chaque-cellule-depuis-sa-base-flux-de-fond-graines-partagees-et-xl_qa_analysis');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T88.A2 — sur des donnees fabriquees, le rapport retrouve E1Q apparie et E2Q par repetition sur P13–P24, compares par Welch aux valeurs de E1 et E2 de l experience XL, leurs IC, les differences et leurs IC, les p bruts et de Holm et les decisions, le cout d une periode etant la somme de tous ses tours',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [...defautsDExecution(s.Q, true), ...defautsDeDonnees(s)];
      // Controle de discrimination (IV) : Bonferroni ne rejetterait pas H2, Holm la rejette.
      exige(
        Math.min(1, 2 * ATTENDU_E2Q.p) >= ALPHA && ATTENDU_E2Q.p_holm < ALPHA && 2 * ATTENDU_E1Q.p < ATTENDU_E2Q.p,
        'holm-et-bonferroni-se-distinguent-sur-ces-donnees',
        `DONNEES-NON-DISCRIMINANTES : p(E1Q) = ${String(ATTENDU_E1Q.p)}, p(E2Q) = ${String(ATTENDU_E2Q.p)}`,
      );
      const xq = analyse(s.Q.appel.resultat, 'xl_qa_analysis');
      if (xq === null) defauts.push(`rapport Q : aucune analyse xl_qa_analysis (cles de premier niveau ${rendu(Object.keys(s.Q.appel.resultat ?? {}))})`);
      else {
        if (!proche(xq.alpha, ALPHA, 1e-12)) defauts.push(`xl_qa_analysis.alpha = ${rendu(xq.alpha)}, attendu 0.05`);
        // 1. Le cout de livraison verte de chaque trajectoire, P13–P24.
        const cells = estObjet(xq.cells) ? xq.cells : {};
        for (const c of CELLULES) {
          const cell = cells[c];
          for (const r of REPETITIONS) {
            const e = estObjet(cell) ? parRepetition(cell.costs, r) : undefined;
            if (!proche(e?.tokens, ATTENDU_COUTS[c][r], 1e-12)) defauts.push(`xl_qa_analysis.cells.${c}.costs rep ${String(r)}.tokens = ${rendu(e?.tokens)}, attendu ${String(ATTENDU_COUTS[c][r])} (somme des jetons de TOUS les tours, P13–P24)`);
          }
        }
        // 2. E1Q et E2Q.
        const verifierEffet = (nom: 'E1Q' | 'E2Q', attendu: typeof ATTENDU_E1Q): void => {
          const e = xq[nom];
          if (!estObjet(e)) {
            defauts.push(`xl_qa_analysis.${nom} absent`);
            return;
          }
          for (const r of REPETITIONS) {
            const v = parRepetition(e.values, r);
            if (!proche(v?.value, attendu.valeurs[r - 1] as number, 1e-9)) defauts.push(`${nom}.values rep ${String(r)} = ${rendu(v?.value)}, attendu ${String(attendu.valeurs[r - 1])}`);
          }
          if (liste(e.values).length !== REPETITIONS.length) defauts.push(`${nom}.values : ${String(liste(e.values).length)} valeur(s), attendu 2`);
          if (e.n !== REPETITIONS.length) defauts.push(`${nom}.n = ${rendu(e.n)}, attendu 2`);
          for (const k of ['mean', 'sd', 'reference_mean', 'difference', 't', 'df'] as const) {
            if (!proche(e[k], attendu[k], 1e-6)) defauts.push(`${nom}.${k} = ${rendu(e[k])}, attendu ${String(attendu[k])}`);
          }
          for (const k of ['p', 'p_holm'] as const) {
            if (!procheP(e[k], attendu[k])) defauts.push(`${nom}.${k} = ${rendu(e[k])}, attendu ${String(attendu[k])}`);
          }
          defauts.push(...defautsIntervalle(`${nom}.ci95`, e.ci95, attendu.ic95));
          defauts.push(...defautsIntervalle(`${nom}.difference_ci95`, e.difference_ci95, attendu.difference_ic95));
          if (e.reject !== attendu.reject) defauts.push(`${nom}.reject = ${rendu(e.reject)}, attendu ${String(attendu.reject)}`);
        };
        verifierEffet('E1Q', ATTENDU_E1Q);
        verifierEffet('E2Q', ATTENDU_E2Q);
        // 3. Les 10 + 10 valeurs de l'experience XL, lues dans le fichier archive.
        const xx = xq.experience_xl;
        if (!estObjet(xx)) defauts.push('xl_qa_analysis.experience_xl absent');
        else {
          if (typeof xx.source !== 'string' || !xx.source.endsWith('experience-reel-2026-11-06-f-platform-xl.json')) defauts.push(`experience_xl.source = ${rendu(xx.source)}, attendu ${SOURCE_XL}`);
          for (const k of ['E1', 'E2'] as const) {
            const b = xx[k];
            const a = EXPERIENCE_XL[k];
            if (!estObjet(b)) {
              defauts.push(`experience_xl.${k} absent`);
              continue;
            }
            const vals = Array.isArray(b.values) ? b.values : [];
            if (vals.length !== 10 || a.valeurs.some((v, i) => !proche(vals[i], v, 1e-9))) defauts.push(`experience_xl.${k}.values = ${court(rendu(vals), 400)}, attendu (analyse_xl.${k}.values, repetitions 1 a 10) ${rendu(a.valeurs)}`);
            if (!proche(b.mean, a.mean, 1e-9)) defauts.push(`experience_xl.${k}.mean = ${rendu(b.mean)}, attendu ${String(a.mean)}`);
            if (!proche(b.sd, a.sd, 1e-9)) defauts.push(`experience_xl.${k}.sd = ${rendu(b.sd)}, attendu ${String(a.sd)}`);
          }
        }
      }
      aucunDefaut(defauts, 'E1Q-apparie-E2Q-welch-contre-l-experience-xl-holm-et-decisions-sur-le-cout-de-livraison-verte');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T88.A3 — par cellule et par periode : cout de livraison verte, cout de la livraison, part en corrections, tours, clauses rouges au tour 0 dont regressions, note de controle, note de fond, cout par clause, dollars de tous les tours ; par repetition : pente de ln(jetons par clause) et son IC a 95 %',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [...defautsDExecution(s.Q, true), ...defautsDeDonnees(s)];
      const xq = analyse(s.Q.appel.resultat, 'xl_qa_analysis');
      if (xq === null) defauts.push(`rapport Q : aucune analyse xl_qa_analysis (cles de premier niveau ${rendu(Object.keys(s.Q.appel.resultat ?? {}))})`);
      else {
        defauts.push(...defautsCellulesNommees('Q xl_qa_analysis', xq, s.Q));
        const cells = estObjet(xq.cells) ? xq.cells : {};
        for (const c of CELLULES) {
          const cell = cells[c];
          const et0 = `xl_qa_analysis.cells.${c}`;
          if (!estObjet(cell)) continue; // deja nomme
          const ps = liste(cell.periods);
          const idx = ps.map((p) => indexDePeriode(p.period));
          if (rendu(idx) !== rendu(PERIODES_Q)) defauts.push(`${et0}.periods : periodes ${rendu(idx)}, attendu 13 a 24 dans l'ordre`);
          const trajs = s.Q.trajectoires.filter((t) => t.cellule === c);
          for (const n of PERIODES_Q) {
            const p = ps.find((q) => indexDePeriode(q.period) === n);
            const et = `${et0} P${nn(n)}`;
            if (p === undefined) {
              defauts.push(`${et} : periode absente du rapport`);
              continue;
            }
            const k = CLAUSES_DU_TICKET[n] as number;
            if (p.ticket_clauses !== k) defauts.push(`${et}.ticket_clauses = ${rendu(p.ticket_clauses)}, attendu ${String(k)}`);
            const m = {
              cout: [] as number[],
              livraison: [] as number[],
              parClause: [] as number[],
              part: [] as number[],
              tours: [] as number[],
              rouges: [] as number[],
              regressions: [] as number[],
              ctlSat: [] as number[],
              ctlReg: [] as number[],
              fond: [] as number[],
              dollars: [] as number[],
            };
            for (const t of trajs) {
              const r = t.repetition as Rep;
              const etr = `${et} rep ${String(r)}`;
              const jetons = jetonsDesTours(c, r, n);
              const rouges = rougesAuTour0(s.Q, t.cle, n);
              const ligne = noteeDe(s.Q, t.cle, n);
              const fond = noteDeFond(ligne);
              if (rouges === null || ligne === undefined || fond === null) {
                defauts.push(`${etr} : tours ou ligne notee illisibles (rouges ${rendu(rouges)}, ligne ${ligne === undefined ? 'absente' : 'presente'}, note de fond ${rendu(fond)})`);
                continue;
              }
              const regressions = rouges.filter((x) => s.entrees.has(x) && (s.entrees.get(x) as number) < n);
              const cibles = Object.values(ligne.targeted ?? {});
              const controle = {
                seed: ligne.seed,
                commit_sha: ligne.commit_sha,
                satisfied: cibles.filter((v) => v.score === 1).length,
                total: cibles.length,
                regressions: idsTries(ligne.regressions) ?? [],
              };
              const cout = somme(jetons);
              const corrections = somme(jetons.slice(1));
              const dollars = somme(jetons.map((j, i) => dollarsDuTour(j, i)));
              m.cout.push(cout);
              m.livraison.push(jetons[0] as number);
              m.parClause.push(cout / k);
              m.part.push(corrections / cout);
              m.tours.push(jetons.length);
              m.rouges.push(rouges.length);
              m.regressions.push(regressions.length);
              m.ctlSat.push(controle.satisfied);
              m.ctlReg.push(controle.regressions.length);
              m.fond.push(fond);
              m.dollars.push(dollars);
              const e = parRepetition(p.repetitions, r);
              if (e === undefined) {
                defauts.push(`${etr} : repetition absente de ${et}.repetitions`);
                continue;
              }
              if (!proche(e.tokens, cout, 1e-12)) defauts.push(`${etr}.tokens = ${rendu(e.tokens)}, attendu ${String(cout)} (tous les tours)`);
              if (!proche(e.delivery_tokens, jetons[0] as number, 1e-12)) defauts.push(`${etr}.delivery_tokens = ${rendu(e.delivery_tokens)}, attendu ${String(jetons[0])}`);
              if (!proche(e.correction_tokens, corrections, 1e-12)) defauts.push(`${etr}.correction_tokens = ${rendu(e.correction_tokens)}, attendu ${String(corrections)}`);
              if (e.turns !== jetons.length) defauts.push(`${etr}.turns = ${rendu(e.turns)}, attendu ${String(jetons.length)}`);
              if (rendu(idsTries(e.red_at_turn0)) !== rendu(rouges)) defauts.push(`${etr}.red_at_turn0 = ${court(rendu(e.red_at_turn0), 200)}, attendu ${rendu(rouges)}`);
              if (rendu(idsTries(e.regressions_at_turn0)) !== rendu(regressions)) defauts.push(`${etr}.regressions_at_turn0 = ${court(rendu(e.regressions_at_turn0), 200)}, attendu ${rendu(regressions)}`);
              const ctl = e.control;
              if (!estObjet(ctl) || ctl.seed !== controle.seed || ctl.commit_sha !== controle.commit_sha || ctl.satisfied !== controle.satisfied || ctl.total !== controle.total || rendu(idsTries(ctl.regressions)) !== rendu(controle.regressions)) {
                defauts.push(`${etr}.control = ${court(rendu(ctl), 300)}, attendu (ligne notee) ${rendu(controle)}`);
              }
              if (!proche(e.background_score, fond, 1e-12)) defauts.push(`${etr}.background_score = ${rendu(e.background_score)}, attendu (ligne notee) ${String(fond)}`);
              if (!proche(e.cost_usd, dollars, 1e-9)) defauts.push(`${etr}.cost_usd = ${rendu(e.cost_usd)}, attendu ${String(dollars)} (total_cost_usd de tous les tours)`);
            }
            if (m.cout.length !== trajs.length || m.cout.length === 0) continue;
            defauts.push(...defautsStat(`${et}.cost`, p.cost, stat(m.cout)));
            defauts.push(...defautsStat(`${et}.delivery_cost`, p.delivery_cost, stat(m.livraison)));
            defauts.push(...defautsStat(`${et}.cost_per_clause`, p.cost_per_clause, stat(m.parClause)));
            defauts.push(...defautsStat(`${et}.correction_share`, p.correction_share, stat(m.part)));
            defauts.push(...defautsStat(`${et}.turns`, p.turns, stat(m.tours)));
            defauts.push(...defautsStat(`${et}.red_at_turn0`, p.red_at_turn0, stat(m.rouges)));
            defauts.push(...defautsStat(`${et}.regressions_at_turn0`, p.regressions_at_turn0, stat(m.regressions)));
            defauts.push(...defautsStat(`${et}.control_satisfied`, p.control_satisfied, stat(m.ctlSat)));
            defauts.push(...defautsStat(`${et}.control_regressions`, p.control_regressions, stat(m.ctlReg)));
            defauts.push(...defautsStat(`${et}.background_score`, p.background_score, stat(m.fond)));
            defauts.push(...defautsStat(`${et}.cost_usd`, p.cost_usd, stat(m.dollars)));
          }
          // Les pentes, par repetition.
          for (const r of REPETITIONS) {
            const a = ATTENDU_PENTES[c][r];
            const e = parRepetition(cell.slopes, r);
            const et = `${et0}.slopes rep ${String(r)}`;
            if (e === undefined) {
              defauts.push(`${et} absente`);
              continue;
            }
            if (!proche(e.slope, a.pente, 1e-6)) defauts.push(`${et}.slope = ${rendu(e.slope)}, attendu ${String(a.pente)}`);
            defauts.push(...defautsIntervalle(`${et}.ci95`, e.ci95, a.ic95));
          }
        }
      }
      aucunDefaut(defauts, 'criteres-secondaires-par-cellule-et-par-periode-et-pentes-par-repetition');
    },
    CASE_TIMEOUT_MS,
  );
});

/** Les cellules d'une analyse (`xl_analysis` ou `xl_qa_analysis`) : bras et trajectoires exactes. */
function defautsCellulesNommees(etiquette: string, a: Json, x: Execution): string[] {
  const d: string[] = [];
  const cells = estObjet(a.cells) ? a.cells : {};
  for (const c of CELLULES) {
    const cell = cells[c];
    if (!estObjet(cell)) {
      d.push(`${etiquette}.cells.${c} absente`);
      continue;
    }
    if (cell.arm !== BRAS_DE_LA_CELLULE[c]) d.push(`${etiquette}.cells.${c}.arm = ${rendu(cell.arm)}, attendu ${BRAS_DE_LA_CELLULE[c]}`);
    const vues = liste(cell.trajectories).map((e) => `${rendu(e.repetition)}#${rendu(e.trajectory_key)}`).sort();
    const attendues = x.trajectoires.filter((t) => t.cellule === c).map((t) => `${String(t.repetition)}#${rendu(t.cle)}`).sort();
    if (rendu(vues) !== rendu(attendues)) d.push(`${etiquette}.cells.${c}.trajectories = ${court(rendu(vues), 400)}, attendu ${court(rendu(attendues), 400)}`);
  }
  return d;
}
