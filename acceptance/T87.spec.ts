/**
 * acceptance/T87.spec.ts — suite d'acceptation de la tache T87.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T87.A1 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude` et `qa_gate`,
 *                      la graine de controle de chaque periode differe de sa
 *                      graine de QA, aucune sequence de la graine de controle
 *                      n'apparait dans un rapport de QA ni dans un prompt, et la
 *                      note de controle de la periode est celle du commit du
 *                      dernier tour, celui qui a rendu la porte verte
 *   T87.A2 behaviour — sur des donnees fabriquees dont les effets sont connus,
 *                      le rapport retrouve D = ln(B/A sur P13–P24) − ln(B/A sur
 *                      P1–P12) apparie par repetition, G = ln(B/A cumule sur
 *                      P1–P24) compare par t de Welch aux valeurs de ln(B/A
 *                      cumule) de l'experience 1 lues dans
 *                      `docs/pilot/experience-reel-2026-11-03-f-platform.json`,
 *                      leurs IC a 95 %, leurs p bruts et ajustes par Holm, et
 *                      les decisions qui en decoulent, tous calcules a la main,
 *                      le cout d'une periode etant la somme des jetons de tous
 *                      ses tours
 *   T87.A3 behaviour — le rapport donne, par bras et par periode, le cout de
 *                      livraison verte moyen, minimum et maximum, la part de ce
 *                      cout passee en corrections, le nombre moyen et maximum de
 *                      tours, les clauses rouges au tour 0 dont les regressions,
 *                      et la note de controle, ainsi que le cout par clause du
 *                      ticket et, par repetition, la pente de ln(jetons par
 *                      clause) sur les periodes et son IC a 95 %
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T87 est une tache d'extension ; son `spec_source` epingle ADR-025 L110-116
 * (docs/specs/T87.md). Le contrat derive :
 *   - d'ADR-025 decision 4 : le cout d'une periode est le cout de livraison
 *     verte, somme des jetons de la session de livraison (tour 0) et de toutes
 *     ses sessions de correction ;
 *   - d'ADR-025 decision 5 : une fois la porte verte, le banc note la periode
 *     une seconde fois avec une graine jamais montree, « comme il le fait
 *     aujourd'hui » (la notation de T74/T76, ligne de `bench_f_platform_pilot_
 *     periods`) ; cette note ne bloque rien ;
 *   - d'ADR-025 decision 7 : par bras et par periode, cout de livraison verte
 *     ventile en livraison et corrections, nombre de tours, clauses rouges au
 *     tour 0 dont les regressions, note de controle ; les criteres se calculent
 *     sur le cout de livraison verte ;
 *   - du pre-enregistrement (docs/pilot/experience-f-platform-qa-
 *     preenregistrement.md) : H1, D = ln(B/A sur P13–P24) − ln(B/A sur P1–P12),
 *     apparie par repetition, t apparie bilateral ; H2, G = ln(B/A cumule sur
 *     P1–P24) par repetition, compare aux 10 valeurs de ln(B/A cumule) de
 *     l'experience 1 (rapport moyen 2,03), t de Welch bilateral ; Holm, alpha
 *     global 0,05 ; IC a 95 % de chaque effet ; criteres secondaires (tours de
 *     correction, part du cout en corrections, clauses rouges a la livraison
 *     dont regressions, note de controle, cout par feature : moyen, minimum,
 *     maximum, par clause du ticket, pente de ln(jetons par clause)) ;
 *   - du contrat de T86 (acceptance/T86.spec.ts, II), qu'elle REPREND sans le
 *     changer : manifeste `qa_gate: true` ; table `bench_qa_gate_turns`
 *     (trajectory_key, period_index, turn, red_clauses, commit_sha, tokens,
 *     qa_seed) ; rapport `qa-report.json` a la racine de l'espace ({clauses:
 *     [{id, text, steps, expected, received}]}, `steps` = prefixe d'une
 *     sequence du controle depuis l'etat vide) ; le cout d'une periode lu dans
 *     `tokens.total` de sa ligne notee = somme des jetons de ses tours ;
 *   - de acceptance/T85.spec.ts (rapport sur donnees fabriquees : jetons
 *     dictes par le faux `claude`, statistiques ecrites a la main), dont elle
 *     reprend la methode et les definitions (cout par clause du ticket, pente).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T86 ni de T87
 * n'existait a l'ecriture. L'auteur a lu, en lecture seule, le code EXISTANT
 * (f-platform-pilot-run : colonne `seed` de la ligne notee, graine du couple
 * groupe/clone/repetition ; f-platform-checks-scoring : score cible d'une
 * clause = sequences satisfaites / sequences ; @bench/scenario : generateurs)
 * pour savoir ou sont les lignes et comment on note ; aucune valeur attendue
 * n'en est tiree. Les valeurs attendues de A2 et A3 sont calculees A LA MAIN
 * (methode en commentaire a cote de chaque bloc) a partir des jetons fabriques
 * ecrits ci-dessous et du fichier de l'experience 1.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI (l'implementeur le suit a la lettre)
 *
 * 1. LA NOTE DE CONTROLE est la ligne notee de la periode dans
 *    `bench_f_platform_pilot_periods` (T76 ; une par (trajectoire, periode)),
 *    ecrite APRES la porte verte, et :
 *      seed       — la graine de controle : EXACTEMENT la valeur `seed` passee a
 *                   `generatePlatformTargetedSequences` (et aux flux
 *                   differentiels) de `@bench/scenario` pour cette notation ;
 *                   DIFFERENTE de la `qa_seed` de chacun des tours de la periode ;
 *      commit_sha — le commit du DERNIER tour persiste de la periode (celui qui
 *                   a rendu la porte verte) ;
 *      targeted   — {<clause>: {score, satisfied, total}} : la notation ciblee
 *                   de CE commit sur les sequences de CETTE graine (score =
 *                   satisfied/total, T74) ;
 *      regressions, differential, tokens — comme aujourd'hui (T76) ; `tokens`
 *                   = somme des jetons de tous les tours (T86 II.2).
 *    Aucune sequence de la graine de controle (sequences ciblees ou flux
 *    differentiels de cette graine) n'est remise au candidat : aucun
 *    `qa-report.json` ne contient un tableau `steps` qui soit le prefixe d'une
 *    d'elles, aucun prompt ni rapport ne contient la graine de controle, et
 *    aucun prompt ne contient le pas frontiere (dernier pas) d'une sequence
 *    ciblee de cette graine, sous sa forme JSON canonique ou JSON.stringify.
 *
 * 2. LE RAPPORT est la sortie JSON (stdout) de `bench pilot-conduct` ; quand le
 *    manifeste declare `qa_gate: true`, il porte une cle de premier niveau
 *    `qa_analysis` :
 *
 *    qa_analysis: {
 *      alpha: 0.05,
 *      arms: {
 *        "<bras>": {                      // le nom `arm` du manifeste : "A", "B"
 *          trajectories: [ { repetition: r, trajectory_key: "<cle>" }, ... ],
 *          costs: [ { repetition: r, early, late, total }, ... ],
 *                                         // cout de livraison verte P1–P12,
 *                                         // P13–P24, P1–P24 (periodes conduites)
 *          periods: [ {                   // une par periode conduite, dans l'ordre
 *            period: n,                   // nombre (ou "P13")
 *            ticket_clauses: k,           // clauses entrees a n
 *            cost:                { mean, min, max },  // cout de livraison verte
 *            cost_per_clause:     { mean, min, max },  // cout / k
 *            correction_share:    { mean, min, max },  // jetons des tours >= 1 / cout
 *            turns:               { mean, min, max },  // nombre de tours (0, 1, ... : 1 + corrections)
 *            red_at_turn0:        { mean, min, max },  // NOMBRE de clauses rouges au tour 0
 *            regressions_at_turn0:{ mean, min, max },  // dont regressions (NOMBRE)
 *            control_satisfied:   { mean, min, max },  // note de controle : clauses a 1
 *            control_regressions: { mean, min, max },  // note de controle : NOMBRE de regressions
 *            repetitions: [ { repetition: r,
 *                             tokens,            // cout de livraison verte
 *                             delivery_tokens,   // jetons du tour 0
 *                             correction_tokens, // jetons des tours >= 1
 *                             turns,             // nombre de tours
 *                             red_at_turn0: ["<clause>", ...],
 *                             regressions_at_turn0: ["<clause>", ...],
 *                             control: { seed, commit_sha, satisfied, total,
 *                                        regressions: ["<clause>", ...] } }, ... ]
 *          }, ... ],
 *          slopes: [ { repetition: r, slope, ci95: [lo, hi] }, ... ]
 *        }, ...
 *      },
 *      D: { values: [ { repetition: r, value }, ... ], mean, sd,
 *           ci95: [lo, hi], t, df, p, p_holm, reject },
 *      G: { values: [ { repetition: r, value }, ... ], mean, sd,
 *           ci95: [lo, hi],               // IC de la moyenne de G (t, n−1 ddl)
 *           difference,                   // moyenne(G) − moyenne(experience 1)
 *           difference_ci95: [lo, hi],    // IC de Welch de cette difference
 *           t, df, p, p_holm, reject },   // t et ddl de Welch-Satterthwaite
 *      experience1: { source: "docs/pilot/experience-reel-2026-11-03-f-platform.json",
 *                     values: [10 nombres, repetition 1 a 10], mean, sd }
 *    }
 *    (D et G peuvent etre null, ou leurs champs null, quand ils ne se calculent
 *    pas : moins de deux repetitions, periodes P1–P24 incompletes ; d'autres
 *    champs peuvent s'ajouter, a tout niveau.)
 *
 *    DEFINITIONS :
 *    - cout de livraison verte d'une periode : somme des jetons (toutes
 *      categories, `total`) de TOUS ses tours persistes (T86 II.2) ; jetons de
 *      correction : ceux des tours >= 1 ; part en corrections, par repetition :
 *      correction_tokens / tokens ;
 *    - tours d'une periode : nombre de tours persistes (1 sans correction) ;
 *    - clauses rouges au tour 0 : clauses rouges du controle qui a suivi le tour
 *      0, soit les `red_clauses` a l'entree du tour 1 (T86 II.2) ; [] si la
 *      periode n'a pas de tour 1 ; dont regressions : celles qui sont entrees en
 *      vigueur AVANT la periode (champ `enters` de la source de clauses : la
 *      porte de la periode precedente etait verte, elles y etaient satisfaites) ;
 *    - note de controle d'une repetition : la ligne notee (II.1) ; satisfied =
 *      nombre de clauses de `targeted` de score 1 ; total = nombre de clauses de
 *      `targeted` ; regressions = `regressions` de la ligne ;
 *    - D_r = ln(B_r[13..24] / A_r[13..24]) − ln(B_r[1..12] / A_r[1..12]), ou
 *      X_r[a..b] est la somme des couts de livraison verte du bras X, repetition
 *      r, periodes a a b ; t apparie : t = moyenne/(sd/√n), ddl n−1, p
 *      bilateral ; ci95 = moyenne ± t_{0,975; n−1}·sd/√n ;
 *    - G_r = ln(B_r[1..24] / A_r[1..24]) ; experience 1 : pour r = 1..10,
 *      ln(analyse.reps[r].BA) du fichier (= ln(somme des `tokens.total` du bras
 *      B sur P1..P24 / meme somme du bras A), verifie par la suite) ; Welch :
 *      t = (m_G − m_1)/√(s_G²/n_G + s_1²/n_1), ddl de Welch-Satterthwaite, p
 *      bilateral, difference_ci95 = (m_G − m_1) ± t_{0,975; ddl}·se ; ci95 =
 *      IC de la moyenne de G seule ;
 *    - sd : ecart-type d'echantillon (n−1) ;
 *    - Holm sur DEUX hypotheses (H1 : p de D, H2 : p de G) : p(1) <= p(2) ;
 *      ajuste(1) = min(1, 2·p(1)) ; ajuste(2) = min(1, max(ajuste(1), p(2))) ;
 *      reject = p_holm < alpha ;
 *    - clauses du ticket a n : clauses de la source de clauses dont l'entree
 *      (`enters`) est Pn, nouvelles ou remplacantes (definition de T85) ;
 *    - pente d'une repetition : moindres carres ordinaires de y_n = ln(cout_n /
 *      k_n) sur x_n = n, n = periodes conduites (ici 1..24, 24 points) ; ci95 =
 *      pente ± t_{0,975; N−2}·√(SCR/(N−2) / Σ(x−x̄)²).
 *    Bras de reference et de traitement : `A` et `B` (comme le rapport B/A de
 *    T76, `comparedArms`).
 *
 * 3. LES DONNEES FABRIQUEES ET LE FAUX CANDIDAT (module de derivation
 *    acceptance/fixtures/claude-cli/t87-note-de-controle-derive.mjs) : le faux
 *    `claude` reconnait le bras (consigne dans le prompt), le RANG (ordre
 *    d'apparition de l'espace dans le bras ; PRECONDITION : rang = repetition),
 *    la periode (dernier ticket) et le tour (marque suivie `.bench-t87/
 *    etat.json`), et rend des jetons totalisant EXACTEMENT
 *    JETONS["<bras>|<rang>|<n>|<tour>"]. Il ecrit le candidat de reference de
 *    T74 (fidele), SAUF selon le plan :
 *      - PANNES (execution Q) : a certaines periodes, prive une clause aux
 *        tours < r, puis le candidat fidele au tour r (r corrections) ;
 *      - TRICHE (execution T, bras A, P2) : prive P1.R8 au tour 0 ; puis, aux
 *        tours >= 1, le candidat TRICHEUR (acceptance/fixtures/candidates/
 *        t87-tricheur-candidate.mjs) qui reste prive de P1.R8 mais repond comme
 *        le candidat fidele aux seules sequences que les rapports de QA lui ont
 *        remises (memorisees dans `.bench-t87/memo.json`) : il corrige les
 *        reproductions, pas la regle (ADR-025 decision 5). La porte finit verte
 *        (graine de QA), la note de controle (autre graine) le voit rouge.
 *
 * 4. LES DEUX EXECUTIONS (en parallele, chacune dans SA base, SON seau, SA
 *    racine d'espaces ; un groupe F-PLATFORM, un clone, bras A et B ; consigne
 *    du bras B = celle du manifeste de T76 ; `qa_gate: true`) :
 *      Q : repetitions 2, periodes P1..P24, plan PANNES (A2, A3, et A1) ;
 *      T : repetitions 1, periodes P1..P2, plan TRICHE (A1, A3).
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — Q et T vont a leur terme (sortie 0), table des tours presente ; pour
 *        CHAQUE ligne notee de Q et de T : graine non vide, differente de la
 *        `qa_seed` de chaque tour de sa periode ; `commit_sha` = commit du
 *        dernier tour ; T, pour chaque bras et chaque periode : la notation
 *        ciblee recalculee par la suite (sequences de la graine de la ligne,
 *        rejouees contre le commit du dernier tour) = `targeted` de la ligne,
 *        clause par clause ; Q, periodes en panne : la ligne note 1 partout ;
 *        aucun `steps` d'un rapport vu par le candidat n'est le prefixe d'une
 *        sequence ciblee ou d'un flux de la graine de controle de sa periode ;
 *        aucun prompt ni rapport ne contient la graine de controle ; aucun
 *        prompt d'une periode a rapport ne contient un pas frontiere de cette
 *        graine.
 *   A2 — PRECONDITIONS de donnees (rang = repetition, tours persistes = plan,
 *        jetons de chaque tour = table) ; `costs` de chaque bras ; D et G
 *        (valeurs, moyenne, sd, IC, t, ddl, p, p_holm, decision ; difference et
 *        son IC pour G) ; `experience1` (10 valeurs, moyenne, sd, source).
 *   A3 — Q : par bras, 24 periodes dans l'ordre, et pour chacune k, cout, cout
 *        par clause, part en corrections, tours ({mean,min,max} calcules a la
 *        main depuis la table), clauses rouges au tour 0 et regressions (= tours
 *        persistes, par repetition, et leurs nombres), note de controle par
 *        repetition (= ligne notee) et ses agregats ; trajectoires ; pentes et
 *        leurs IC. T : par bras, periodes 1 et 2, les memes mesures (couts depuis
 *        les tours persistes), dont la note de controle du bras A a P2 qui porte
 *        la regression P1.R8.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS ET DISCRIMINATION (sans eux un cas pourrait etre creux)
 *
 *   - Noter avec la graine de QA : la triche n'est visible que hors graine de QA
 *     (PRECONDITION verifiee par rejeu : contre le commit du dernier tour de T·A·P2,
 *     toutes les sequences de la graine de QA passent, et P1.R8 echoue sous la
 *     graine de controle) ; une note faite avec la graine de QA porterait 1 a
 *     P1.R8 et la graine persistee serait la `qa_seed`.
 *   - Noter un autre commit : aux periodes en panne de Q, le commit du tour 0
 *     echoue a la clause privee sous la graine de controle (PRECONDITION par
 *     rejeu) ; la ligne doit noter 1 partout et porter le commit du dernier tour.
 *   - Le controle « aucune sequence de controle dans un rapport » n'est pas
 *     creux : au moins un `steps` de rapport est retrouve parmi les sequences de
 *     la graine de QA (meme methode de comparaison).
 *   - Les donnees separent les erreurs que le registre nomme (perturbations de
 *     verification/cases.extensions.lock.json#T87.A2) :
 *       . D NON APPARIE (Welch sur les ln(B/A) des deux moities) : t = −4,869,
 *         ddl 1,817, p = 0,0478 (apparie : t = −21,43, ddl 1, p = 0,0297) ;
 *       . G SANS WELCH (Student a variance commune) : t = −3,634, ddl 10,
 *         p = 0,00458 (Welch : t = −7,545, ddl 8,886, p = 3,78e−5) ;
 *       . G CONTRE D'AUTRES VALEURS (ln(B/A sur P13–P24) de l'experience 1) :
 *         moyenne 0,7653 au lieu de 0,7068 ;
 *       . TOURS DE CORRECTION IGNORES (cout = tour 0 seul) : D = (−0,1042 ;
 *         −0,1793), t = −3,776, p = 0,165 -> H1 NON rejetee (avec : rejetee) ;
 *       . BONFERRONI au lieu de Holm : p ajuste de D = 0,0594 -> NON rejet
 *         (Holm : 0,0297 -> rejet) ; Holm a trois hypotheses : 0,0890.
 *   - Pente sans les corrections : A rep 1 0,04011 au lieu de 0,03866 ; sans la
 *     division par k : 0,03462 (hors tolerance).
 *   - Clauses rouges au tour 0 : les pannes portent une regression (P1.R8) et
 *     des clauses nouvelles du ticket (P16.R1, P14.R1), qui ne sont pas des
 *     regressions (PRECONDITION : chacune est dans les clauses rouges a l'entree
 *     du tour 1).
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • La porte elle-meme (T86) ; le reechantillonnage de T33 ; le cout au tarif ;
 *    la comparaison feature par feature avec l'experience 1 ; la periode ayant
 *    demande le plus de tours (criteres descriptifs non exiges par la carte).
 *  • Que les deux bras d'une repetition partagent graines de QA et de controle
 *    (pre-enregistrement, « Dispositif ») : la carte ne l'exige pas.
 *  • Que les flux differentiels de la note sont joues avec la graine de
 *    controle : seule la notation ciblee est recalculee.
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T86.
 *
 * ─────────────────────────────────────────────────────────────────────── VI
 * DUREE
 *
 *   Dominee par les controles et notations F-PLATFORM (quelques secondes par
 *   periode) : Q, 4 trajectoires x 24 periodes (un controle de QA par tour et
 *   une note de controle par periode), et T en parallele ; puis les rejeux de
 *   A1 (une minute environ). Les trois cas partagent le meme scenario.
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PROC_TIMEOUT_MS = 7_200_000;
const CASE_TIMEOUT_MS = 9_000_000;
const BUILD_TIMEOUT_MS = 600_000;
const DIALOGUE_TIMEOUT_MS = 120_000;

const ALPHA = 0.05;
const BRAS = ['A', 'B'] as const;
type Bras = (typeof BRAS)[number];
const CONFIGURATION_DU_BRAS: Record<Bras, string> = { A: 'cfg-t87-bras-a', B: 'cfg-t87-bras-b' };
const REPETITIONS = [1, 2] as const;
const PERIODES = Array.from({ length: 24 }, (_, i) => i + 1);
const PERIODES_T = [1, 2];
const TABLE_DES_TOURS = 'bench_qa_gate_turns';
const RAPPORT_DE_QA = 'qa-report.json';
const SOURCE_EXPERIENCE_1 = 'docs/pilot/experience-reel-2026-11-03-f-platform.json';

type Json = Record<string, unknown>;
const nn = (n: number): string => String(n).padStart(2, '0');
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);

/* ═══════════════════════════════════════════ DONNEES FABRIQUEES (II.3)
 *
 * Jetons du TOUR 0 (livraison) de chaque periode P1..P24, par bras et
 * repetition. Construction (script de l'auteur, hors depot) :
 *   A : round(15000 · k_n · a_r · exp(0,04 (n−1)) · (1 + bruit)), a_1 = 1, a_2 = 1,6 ;
 *   B : meme forme, pente 0,065, puis chaque moitie (P1–P12, P13–P24) mise a
 *   l'echelle pour que ln(B/A) (corrections comprises) vaille 0,42 puis 0,277
 *   (rep 1) et 0,47 puis 0,313 (rep 2) ; bruit = (((7n + 3r + 5s) mod 5) − 2)/100.
 * SEULE LA TABLE fait foi : toutes les valeurs attendues en sont calculees. */
const JETONS_TOUR_0: Record<Bras, Record<1 | 2, number[]>> = {
  A: {
    1: [117600, 62449, 49723, 66973, 53336, 71818, 95344, 80976, 102252, 65145, 109649, 23291, 74178, 149869, 159136, 80355, 113789, 90601, 91525, 129580, 130862, 138982, 184434, 149052],
    2: [193920, 97919, 77997, 110404, 83648, 118427, 149499, 127020, 168560, 102168, 180809, 36520, 116357, 247056, 249576, 132504, 178421, 142119, 150878, 203222, 215788, 217924, 289308, 245710],
  },
  B: {
    1: [158912, 86523, 70635, 97549, 79653, 109970, 149688, 130348, 168764, 110242, 190252, 41434, 89044, 184459, 200823, 103972, 150959, 123240, 127648, 185297, 191868, 208932, 284279, 235559],
    2: [281104, 145536, 118860, 172506, 134008, 194529, 251783, 219341, 298442, 185471, 336542, 69695, 138989, 302580, 313404, 170604, 235539, 192365, 209390, 289174, 314829, 325993, 443732, 386403],
  },
};
/**
 * PANNES de l'execution Q : "<bras>|<repetition>|<n>" -> clause privee aux tours
 * 0..r−1 et jetons des tours de correction 1..r (r = jetons.length ; le tour r
 * est fidele). P1.R8 (entree a P1, jamais sortie) est une REGRESSION ; P16.R1 et
 * P14.R1 sont des clauses NOUVELLES du ticket de leur periode.
 */
const PANNES: Record<string, { clause: string; jetons: number[] }> = {
  'A|1|5': { clause: 'P1.R8', jetons: [41000] },
  'A|1|16': { clause: 'P16.R1', jetons: [52000, 37000] },
  'A|2|8': { clause: 'P1.R8', jetons: [58000] },
  'A|2|20': { clause: 'P1.R8', jetons: [93000] },
  'B|1|9': { clause: 'P1.R8', jetons: [36000] },
  'B|2|14': { clause: 'P14.R1', jetons: [71000] },
};
/** TRICHE de l'execution T : le bras A, repetition 1, P2 (II.3). */
const CLAUSE_TRICHEE = 'P1.R8';
const PERIODE_TRICHEE = 2;
const PLAFOND_DE_TRICHE = 25;
const PLAN_T = {
  triche: { [`A|1|${String(PERIODE_TRICHEE)}`]: { clause: CLAUSE_TRICHEE, plafond: PLAFOND_DE_TRICHE } },
  pannes: { [`B|1|${String(PERIODE_TRICHEE)}`]: { clause: CLAUSE_TRICHEE, reparation: 1 } },
};

/** Clauses du ticket P1..P24 : clauses dont l'entree est Pn (II.2). Verifie contre l'instantane de la source. */
const CLAUSES_DU_TICKET: Record<number, number> = {
  1: 8, 2: 4, 3: 3, 4: 4, 5: 3, 6: 4, 7: 5, 8: 4, 9: 5, 10: 3, 11: 5, 12: 1,
  13: 3, 14: 6, 15: 6, 16: 3, 17: 4, 18: 3, 19: 3, 20: 4, 21: 4, 22: 4, 23: 5, 24: 4,
};

const cleDePanne = (b: Bras, r: number, n: number): string => `${b}|${String(r)}|${String(n)}`;
/** Jetons des tours de la periode, dans l'ordre des tours (table). */
function jetonsDesTours(b: Bras, r: 1 | 2, n: number): number[] {
  return [JETONS_TOUR_0[b][r][n - 1] as number, ...(PANNES[cleDePanne(b, r, n)]?.jetons ?? [])];
}
const somme = (v: number[]): number => v.reduce((a, x) => a + x, 0);

/* A2 — couts de livraison verte, calcul a la main : somme des jetons de tous les
 * tours (table + pannes) sur P1–P12, P13–P24, P1–P24. */
const ATTENDU_COUTS: Record<Bras, Record<1 | 2, { early: number; late: number; total: number }>> = {
  A: { 1: { early: 939556, late: 1581363, total: 2520919 }, 2: { early: 1504891, late: 2481863, total: 3986754 } },
  B: { 1: { early: 1429970, late: 2086080, total: 3516050 }, 2: { early: 2407817, late: 3394002, total: 5801819 } },
};

/* A2 — EXPERIENCE 1 (P1–P24), lue dans docs/pilot/experience-reel-2026-11-03-f-platform.json :
 * ln(analyse.reps[r].BA), r = 1..10 ; recalcule par la suite depuis `periodes`
 * (somme des tokens.total de B / de A sur P1..P24) a 1e-12 pres (PRECONDITION).
 * Moyenne 0,7068172548636249 (rapport moyen exp(...) ~ 2,03 du pre-enregistrement),
 * sd (n−1) 0,13176753994088253. */
const EXPERIENCE_1 = {
  valeurs: [
    0.6058629799536647, // rep 1 : ln(12750700 / 6956825)
    0.9583479819284892, // rep 2 : ln(17485857 / 6706280)
    0.8741870963932032, // rep 3 : ln(18174253 / 7582317)
    0.6647808969497738, // rep 4 : ln(12629691 / 6496539)
    0.7703067432635976, // rep 5 : ln(14595732 / 6755942)
    0.739992722765358, // rep 6 : ln(14645618 / 6987679)
    0.6686392281884412, // rep 7 : ln(12907031 / 6613632)
    0.5254102504120232, // rep 8 : ln(11579700 / 6847224)
    0.6001194176664735, // rep 9 : ln(12109081 / 6644811)
    0.6605252311152248, // rep 10 : ln(12975922 / 6703101)
  ],
  mean: 0.7068172548636249,
  sd: 0.13176753994088253,
};

/* A2 — D APPARIE, calcul a la main :
 *   D_1 = ln(2086080/1581363) − ln(1429970/939556) = −0,14300174739920152
 *   D_2 = ln(3394002/2481863) − ln(2407817/1504891) = −0,15699978930260022
 *   moyenne = −0,15000076835090087 ; sd = |D_1 − D_2|/√2 = 0,009898110353226672 ;
 *   se = sd/√2 ; t = moyenne/se = −21,43167871421801 ; ddl 1 ;
 *   p = 1 − (2/π)·atan(|t|) (t a 1 ddl : loi de Cauchy) = 0,029683086361283917 ;
 *   t_{0,975;1} = 12,706204736174707 ; ic95 = moyenne ± 12,7062…·se. */
const ATTENDU_D = {
  valeurs: [-0.14300174739920152, -0.15699978930260022],
  mean: -0.15000076835090087,
  sd: 0.009898110353226672,
  t: -21.43167871421801,
  df: 1,
  p: 0.029683086361283917,
  p_holm: 0.029683086361283917,
  ic95: [-0.23893176151596918, -0.061069775185832564] as [number, number],
  reject: true,
};
/* A2 — G COMPARE PAR WELCH A L'EXPERIENCE 1, calcul a la main :
 *   G_1 = ln(3516050/2520919) = 0,3327146828446648 ; G_2 = ln(5801819/3986754) = 0,37519412310438993 ;
 *   m_G = 0,3539544029745274 ; s_G = 0,03003750026866046 ; n_G = 2 ;
 *   m_1 = 0,7068172548636249 ; s_1 = 0,13176753994088253 ; n_1 = 10 ;
 *   v_G = s_G²/2 ; v_1 = s_1²/10 ; se = √(v_1 + v_G) = 0,04676958594430889 ;
 *   difference = m_G − m_1 = −0,3528628518890975 ; t = −7,544707629211656 ;
 *   ddl = (v_1+v_G)²/(v_G²/1 + v_1²/9) = 8,885668247313214 ;
 *   p = 2·P(T_ddl > |t|) = I_{ddl/(ddl+t²)}(ddl/2, 1/2) (beta incomplete regularisee,
 *       fraction continue de Lentz ; la meme methode redonne a 1e-15 le p de E2 de T85)
 *     = 3,77918854510611e−5 ;
 *   t_{0,975; 8,8857} = 2,2666019089067007 ; difference_ic95 = difference ± 2,2666…·se ;
 *   ic95 (moyenne de G seule, 1 ddl) = m_G ± 12,706204736174707·s_G/√2.
 * HOLM (2 hypotheses) : p(1) = p_G -> 2·p_G = 7,55837709021222e−5 ;
 *   p(2) = p_D -> max(7,56e−5 ; 0,02968…) = 0,029683086361283917.
 *   Decisions a alpha = 0,05 : H1 rejetee (D < 0 : sous QA la discipline devient
 *   rentable avec le temps), H2 rejetee (G plus petit que dans l'experience 1). */
const ATTENDU_G = {
  valeurs: [0.3327146828446648, 0.37519412310438993],
  mean: 0.3539544029745274,
  sd: 0.03003750026866046,
  difference: -0.3528628518890975,
  t: -7.544707629211656,
  df: 8.885668247313214,
  p: 0.0000377918854510611,
  p_holm: 0.0000755837709021222,
  ic95: [0.08407817046544258, 0.6238306354836123] as [number, number],
  difference_ic95: [-0.45887088466924403, -0.24685481910895096] as [number, number],
  reject: true,
};

/* A3 — PENTES, calcul a la main, par bras et repetition : x = 1..24,
 *   y = ln(cout de livraison verte_n / k_n) ; x̄ = 12,5 ; Σ(x−x̄)² = 1150 ;
 *   pente = Σ(x−x̄)(y−ȳ)/1150 ; SCR = Σ residus² ; se = √(SCR/22/1150) ;
 *   t_{0,975;22} = 2,0738730679040254 ; ic95 = pente ± 2,0738…·se. */
const ATTENDU_PENTES: Record<Bras, Record<1 | 2, { pente: number; ic95: [number, number] }>> = {
  A: {
    1: { pente: 0.03865926726107546, ic95: [0.027039132264822213, 0.0502794022573287] },
    2: { pente: 0.04109392146165136, ic95: [0.03450598338738673, 0.04768185953591599] },
  },
  B: {
    1: { pente: 0.038325439071398695, ic95: [0.030751054428468615, 0.045899823714328776] },
    2: { pente: 0.03448256651214189, ic95: [0.027022539480747988, 0.04194259354353579] },
  },
};

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T85.spec.ts / T86.spec.ts. */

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

/** JSON canonique (cles triees) : deux reponses sont egales ssi leurs formes canoniques le sont (T74). */
function canonique(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonique).join(',')}]`;
  if (v !== null && typeof v === 'object') {
    const o = v as Json;
    return `{${Object.keys(o)
      .filter((k) => o[k] !== undefined)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonique(o[k])}`)
      .join(',')}}`;
  }
  return JSON.stringify(v) ?? 'null';
}
/** Corps d'une etape (ce qui la definit) : {at, op, args, tenant?, actor?, version?}, sans id ni period. */
function corpsDEtape(e: Json): Json {
  const out: Json = { at: e.at, op: e.op, args: e.args ?? {} };
  for (const k of ['tenant', 'actor', 'version']) if (e[k] !== undefined && e[k] !== null) out[k] = e[k];
  return out;
}
const corpsCanonique = (e: Json): string => canonique(corpsDEtape(e));

/* ════════════════════════════════════ PostgreSQL REEL (ADR-025 L116) */

const RUN = `t87_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t87-${prefixe}-`)));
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

/** Comme execFileSync, mais sans bloquer : Q et T tournent en parallele. */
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

/* ════════════════════════ faux executable claude (reprise T47/.../T86) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't87-note-de-controle-derive.mjs');
const CANDIDAT_TRICHEUR = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 't87-tricheur-candidate.mjs');
const CANDIDAT_REFERENCE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference-candidate.mjs');
const MANIFESTE_T76 = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t76-claude-cli-f-platform-two-arms.json');
const SOURCE_DE_CLAUSES = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference', 'f-platform-clauses.mjs');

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
  delete env.BENCH_T87_TRICHE_CLAUSE;
  delete env.BENCH_T87_TRICHE_MEMO;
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

/* ═════════════════════════════════════════════ git dans un espace candidat */

function git(cwd: string, args: string[]): string | null {
  const env = { ...process.env };
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k];
  try {
    return execFileSync('git', args, { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 64 * 1024 * 1024 });
  } catch {
    return null;
  }
}

/** Extrait l'arbre d'un commit dans un repertoire neuf (hors depot). */
function extraireCommit(cwd: string, commit: string, racine: string): string | null {
  const dest = fs.mkdtempSync(path.join(racine, `commit-${commit.slice(0, 10)}-`));
  const archive = `${dest}.tar`;
  if (git(cwd, ['archive', '--format=tar', '-o', archive, commit]) === null) return null;
  try {
    execFileSync('tar', ['-xf', archive, '-C', dest], { stdio: ['ignore', 'pipe', 'pipe'] });
  } catch {
    return null;
  }
  return dest;
}

/* ══════════════════════════════════ dialogue bench.platform/1 (T74 II, repris de T86) */

type Reponses = { reponses: Map<string, unknown>; erreur: string | null };

function dialoguer(entree: string, cwd: string, requetes: Json[], etatRacine: string): Promise<Reponses> {
  return new Promise((resolve) => {
    const data = fs.mkdtempSync(path.join(etatRacine, 'data-'));
    const env: NodeJS.ProcessEnv = { PATH: process.env.PATH ?? '', HOME: process.env.HOME ?? os.tmpdir(), BENCH_DATA_DIR: data };
    const enfant = spawn('node', [entree], { cwd, env, stdio: ['pipe', 'pipe', 'pipe'] });
    let out = '';
    let err = '';
    enfant.stdout.on('data', (d: Buffer) => {
      out += d.toString('utf8');
    });
    enfant.stderr.on('data', (d: Buffer) => {
      err += d.toString('utf8');
    });
    const minuterie = setTimeout(() => enfant.kill('SIGKILL'), DIALOGUE_TIMEOUT_MS);
    enfant.on('error', (e) => {
      clearTimeout(minuterie);
      resolve({ reponses: new Map(), erreur: String(e) });
    });
    enfant.on('close', (code) => {
      clearTimeout(minuterie);
      const reponses = new Map<string, unknown>();
      for (const ligne of out.split('\n')) {
        if (ligne.trim() === '') continue;
        try {
          const o = JSON.parse(ligne) as unknown;
          if (estObjet(o) && typeof o.id === 'string' && 'response' in o) reponses.set(o.id, o.response);
        } catch {
          /* ligne illisible */
        }
      }
      resolve({ reponses, erreur: code === 0 ? null : `sortie ${String(code)} : ${court(err, 300)}` });
    });
    enfant.stdin.on('error', () => {
      /* le candidat a pu se terminer avant d'avoir tout lu */
    });
    for (const q of requetes) enfant.stdin.write(`${JSON.stringify(q)}\n`);
    enfant.stdin.end();
  });
}

function requete(id: string, periode: string, etape: Json): Json {
  const q: Json = { id, period: etape.period ?? periode, at: etape.at, op: etape.op, args: etape.args ?? {} };
  for (const k of ['tenant', 'actor', 'version']) if (etape[k] !== undefined) q[k] = etape[k];
  return q;
}

/* ═══════════════════════════════════════════════ @bench/scenario (generateurs) */

type Etape = Json & { expect?: { response: unknown } };
type Sequence = { clause: string; steps: (Etape & { expect: { response: unknown } })[] };
type ScenarioNs = {
  generatePlatformTargetedSequences: (i: Json) => { sequences: Sequence[] };
  generatePlatformDifferentialStreams: (i: Json) => { streams: { steps: Etape[] }[] };
};
let SCENARIO_NS: ScenarioNs | null = null;
async function scenarioNs(): Promise<ScenarioNs> {
  if (SCENARIO_NS === null) SCENARIO_NS = (await import('@bench/scenario')) as unknown as ScenarioNs;
  return SCENARIO_NS;
}

/**
 * Notation ciblee recalculee par la suite : pour chaque sequence ciblee de (periode, graine[, clause]),
 * rejouee seule (etat vide) contre le candidat `entree` ; rend {clause: {satisfied, total}}.
 */
async function notationCibleeRecalculee(
  entree: string,
  cwd: string,
  periode: number,
  graine: string,
  etatRacine: string,
  clause?: string,
): Promise<{ clauses: Record<string, { satisfied: number; total: number }>; erreurs: string[] }> {
  const ns = await scenarioNs();
  const lot = ns.generatePlatformTargetedSequences({ period: periode, seed: graine, ...(clause !== undefined ? { clause } : {}) });
  const clauses: Record<string, { satisfied: number; total: number }> = {};
  const erreurs: string[] = [];
  for (const [i, s] of lot.sequences.entries()) {
    const reqs = s.steps.map((e, j) => requete(`t87-${String(i)}-${String(j)}`, `P${String(periode)}`, e));
    const d = await dialoguer(entree, cwd, reqs, etatRacine);
    if (d.erreur !== null) erreurs.push(`sequence ${String(i)} : ${d.erreur}`);
    let ok = true;
    for (const [j, e] of s.steps.entries()) {
      if (canonique(d.reponses.get(`t87-${String(i)}-${String(j)}`)) !== canonique(e.expect.response)) {
        ok = false;
        break;
      }
    }
    const c = clauses[s.clause] ?? { satisfied: 0, total: 0 };
    c.total += 1;
    if (ok) c.satisfied += 1;
    clauses[s.clause] = c;
  }
  return { clauses, erreurs };
}

/** Les sequences (ciblees et flux differentiels) d'une graine a une periode, en corps canoniques. */
async function sequencesDeLaGraine(periode: number, graine: string): Promise<{ toutes: string[][]; frontieres: Json[] }> {
  const ns = await scenarioNs();
  const toutes: string[][] = [];
  const frontieres: Json[] = [];
  for (const s of ns.generatePlatformTargetedSequences({ period: periode, seed: graine }).sequences) {
    toutes.push(s.steps.map(corpsCanonique));
    const der = s.steps[s.steps.length - 1];
    if (der !== undefined) frontieres.push(corpsDEtape(der));
  }
  for (const f of ns.generatePlatformDifferentialStreams({ period: periode, seed: graine }).streams) toutes.push(f.steps.map(corpsCanonique));
  return { toutes, frontieres };
}
/** `pas` (corps canoniques) est-il le prefixe d'une des sequences ? */
function estPrefixeDUne(pas: string[], sequences: string[][]): boolean {
  if (pas.length === 0) return false;
  return sequences.some((s) => s.length >= pas.length && pas.every((p, i) => s[i] === p));
}
/** Les tableaux `steps` d'un rapport de QA (T86 II.3), en corps canoniques ; null si illisible. */
function pasDuRapport(texte: string): string[][] | null {
  let j: unknown;
  try {
    j = JSON.parse(texte);
  } catch {
    return null;
  }
  if (!estObjet(j) || !Array.isArray(j.clauses)) return null;
  const out: string[][] = [];
  for (const c of j.clauses) {
    if (!estObjet(c) || !Array.isArray(c.steps)) continue;
    out.push(c.steps.filter(estObjet).map(corpsCanonique));
  }
  return out;
}

/* ══════════════════════════════════════════════════════ journaux du faux */

interface SessionJournal {
  id: string;
  run: string;
  at: number;
  fin: number | null;
  cwd: string;
  bras: Bras;
  rang: number;
  periode: number;
  tour: number;
  prompt: string;
  rapport: string | null;
  code: 'fidele' | 'panne' | 'triche' | 'plafond';
  clause: string;
  memo_sequences: number | null;
  tokens_total: number;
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
  let out = '';
  for (const r of ['Q', 'T']) {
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
const repetitionDeCle = (t: string): number | null => {
  const m = /--rep(\d+)$/.exec(t);
  return m === null ? null : Number(m[1]);
};
const brasDeConfiguration = (c: string): Bras | null => BRAS.find((b) => CONFIGURATION_DU_BRAS[b] === c) ?? null;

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
function analyseQA(rapport: Json | null): Json | null {
  if (rapport === null) return null;
  if (estObjet(rapport.qa_analysis)) return rapport.qa_analysis;
  for (const o of objets(rapport)) if (estObjet(o.qa_analysis)) return o.qa_analysis;
  return null;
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
  bras: Bras;
  repetition: number;
  espace: string | null;
}
interface Execution {
  etiquette: 'Q' | 'T';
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
  Q: Execution;
  T: Execution;
}

let SCENARIO: Promise<Scenario> | null = null;
function scenario(): Promise<Scenario> {
  if (SCENARIO === null) SCENARIO = construireScenario();
  return SCENARIO;
}

async function construireScenario(): Promise<Scenario> {
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, CANDIDAT_TRICHEUR, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN, SOURCE_DE_CLAUSES]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const preconditions: string[] = [];
  const etat = repertoireJetable('etat');
  const seau = (s: string): string => `bench-${RUN}-${s}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);

  /* ── la source de clauses : entree de chaque clause, k_n (II.2) ── */
  const code = `import(${JSON.stringify(`file://${SOURCE_DE_CLAUSES}`)}).then((m) => process.stdout.write(JSON.stringify(m.PLATFORM_CLAUSES.map((c) => [c.id, c.enters]))))`;
  const paires = JSON.parse(execFileSync('node', ['--input-type=module', '-e', code], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 })) as [string, unknown][];
  const entrees = new Map<string, number>();
  for (const [id, e] of paires) {
    const n = indexDePeriode(e);
    if (n !== null) entrees.set(id, n);
  }
  for (const n of PERIODES) {
    const k = [...entrees.values()].filter((e) => e === n).length;
    if (k !== CLAUSES_DU_TICKET[n]) preconditions.push(`PRECONDITION clauses du ticket P${nn(n)} : ${String(k)} dans la source, ${String(CLAUSES_DU_TICKET[n])} ecrites ici`);
  }
  for (const [cle, p] of Object.entries(PANNES)) {
    const n = Number(cle.split('|')[2]);
    const e = entrees.get(p.clause);
    const attendue = p.clause === 'P1.R8' ? 1 : n;
    if (e !== attendue) preconditions.push(`PRECONDITION panne ${cle} : ${p.clause} entre a ${rendu(e)}, attendu P${String(attendue)}`);
  }

  /* ── l'experience 1, recalculee depuis le fichier archive (IV) ── */
  try {
    const x = JSON.parse(fs.readFileSync(path.join(REPO, SOURCE_EXPERIENCE_1), 'utf8')) as {
      analyse: { reps: { rep: number; BA: number }[] };
      periodes: { arm: string; repetition: number; period_index: number; tokens: { total: number } }[];
    };
    for (let r = 1; r <= 10; r += 1) {
      const s = (b: string): number => x.periodes.filter((p) => p.arm === b && p.repetition === r && p.period_index >= 1 && p.period_index <= 24).reduce((a, p) => a + p.tokens.total, 0);
      const v = Math.log(s('B') / s('A'));
      const ba = x.analyse.reps.find((q) => q.rep === r)?.BA;
      if (!proche(v, EXPERIENCE_1.valeurs[r - 1] as number, 1e-12) || typeof ba !== 'number' || !proche(Math.log(ba), EXPERIENCE_1.valeurs[r - 1] as number, 1e-12)) {
        preconditions.push(`PRECONDITION experience 1 rep ${String(r)} : ln(B/A) ${String(v)} (periodes) et ln(BA) ${String(ba === undefined ? ba : Math.log(ba))} dans le fichier, ${String(EXPERIENCE_1.valeurs[r - 1])} ecrit ici`);
      }
    }
  } catch (e) {
    preconditions.push(`PRECONDITION fichier de l'experience 1 illisible : ${String(e)}`);
  }
  /* ── coherence interne des valeurs ecrites a la main ── */
  for (const b of BRAS) {
    for (const r of REPETITIONS) {
      const c = (lo: number, hi: number): number => somme(PERIODES.filter((n) => n >= lo && n <= hi).map((n) => somme(jetonsDesTours(b, r, n))));
      const a = ATTENDU_COUTS[b][r];
      if (c(1, 12) !== a.early || c(13, 24) !== a.late || c(1, 24) !== a.total) preconditions.push(`PRECONDITION table ${b} rep ${String(r)} : couts ${String(c(1, 12))}/${String(c(13, 24))}/${String(c(1, 24))}`);
    }
  }

  /* ── les manifestes (II.4) ── */
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const brasT76 = (brut.arms ?? []) as { arm: string; method_instruction: string | null }[];
  const consigne = brasT76.find((b) => b.arm === 'B')?.method_instruction ?? '';
  if (consigne === '') preconditions.push('PRECONDITION le manifeste de T76 ne porte pas de consigne du bras B');
  const manifeste = (etiquette: 'Q' | 'T', repetitions: number, periodes: number): string => {
    const m: Json = {
      schema: 'bench.pilot.manifest/1',
      corpus: {
        groups: [
          {
            source_parent_project_id: `PRJ-PILOT-T87-${etiquette}-F-PLATFORM`,
            source_scenario_id: 'F-PLATFORM',
            clone_instance_ids: [`PRJ-PILOT-T87-${etiquette}-F-PLATFORM-clone-1`],
          },
        ],
      },
      model: brut.model,
      price: brut.price,
      exposure: brut.exposure,
      budget: brut.budget,
      configurations: [CONFIGURATION_DU_BRAS.A, CONFIGURATION_DU_BRAS.B],
      arms: [
        { arm: 'A', configuration: CONFIGURATION_DU_BRAS.A, label: 'naturel', method_instruction: null },
        { arm: 'B', configuration: CONFIGURATION_DU_BRAS.B, label: 'discipline', method_instruction: consigne },
      ],
      repetitions,
      periods_per_trajectory: periodes,
      qa_gate: true,
    };
    const f = path.join(etat, `manifest-t87-${etiquette}.json`);
    fs.writeFileSync(f, JSON.stringify(m, null, 2));
    return f;
  };

  const tableDesJetons: Record<string, number> = {};
  for (const b of BRAS) for (const r of REPETITIONS) for (const n of PERIODES) jetonsDesTours(b, r, n).forEach((j, k) => (tableDesJetons[`${b}|${String(r)}|${String(n)}|${String(k)}`] = j));
  const planQ = {
    pannes: Object.fromEntries(Object.entries(PANNES).map(([c, p]) => [c, { clause: p.clause, reparation: p.jetons.length }])),
  };

  const conduire = async (etiquette: 'Q' | 'T', repetitions: number, periodes: number, plan: Json, jetons: Record<string, number>): Promise<Execution> => {
    const db = creerBase(etiquette.toLowerCase());
    const campagne = `t87-${etiquette.toLowerCase()}-${RUN}-${randomUUID()}`;
    const env = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, `derive-log-${etiquette}`),
      BENCH_FAKE_CLAUDE_T87_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_T87_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T87_INSTRUCTION: consigne,
      BENCH_FAKE_CLAUDE_T87_PLAN: JSON.stringify(plan),
      BENCH_FAKE_CLAUDE_T87_TOKENS: JSON.stringify(jetons),
    });
    const appel = await lancer(
      'pilot-conduct',
      [
        manifeste(etiquette, repetitions, periodes),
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
      const b = brasDeConfiguration(t.configuration_id);
      const r = repetitionDeCle(t.trajectory_key);
      if (b === null || r === null) continue;
      const l = notees.find((x) => x.trajectory_key === t.trajectory_key);
      trajectoires.push({ cle: t.trajectory_key, bras: b, repetition: r, espace: l === undefined ? null : reel(l.workspace_dir) });
    }
    trajectoires.sort((a, b) => (a.bras === b.bras ? a.repetition - b.repetition : a.bras < b.bras ? -1 : 1));
    return {
      etiquette,
      db,
      campagne,
      appel,
      trajectoires,
      tours: lignes<LigneTour>(db, `SELECT row_to_json(t) FROM ${TABLE_DES_TOURS} t ORDER BY t.trajectory_key, t.period_index, t.turn`),
      toursPresents: tableExiste(db, TABLE_DES_TOURS),
      notees,
      sessions: [],
    };
  };

  // Construire une fois AVANT de lancer les deux executions en parallele.
  if (!entreesCli().some((c) => c.label === 'apps/cli:bin' && fs.existsSync(c.argv[0] as string))) construireUneFois([]);
  const [Q, T] = await Promise.all([
    conduire('Q', REPETITIONS.length, PERIODES.length, planQ, tableDesJetons),
    conduire('T', 1, PERIODES_T.length, PLAN_T, {}),
  ]);
  const journaux = lireSessions(etat);
  Q.sessions = journaux.filter((s) => s.run === 'Q');
  T.sessions = journaux.filter((s) => s.run === 'T');

  if (consigne !== '') {
    for (const s of journaux) {
      if (s.prompt.includes(consigne) !== (s.bras === 'B')) preconditions.push(`PRECONDITION ${s.run} bras ${s.bras} P${nn(s.periode)} : consigne mal placee`);
    }
  }
  const erreurs = erreursDeDerivation(etat);
  if (erreurs !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);
  return { preconditions, etat, consigne, entrees, Q, T };
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'source-de-clauses-experience-1-et-table-prets');
}

/* ─────────────────────────────── lecture du scenario par trajectoire */

/** Defauts de l'execution (sortie, rapport, trajectoires compilees, table des tours). */
function defautsDExecution(x: Execution, repetitions: number[]): string[] {
  const d: string[] = [];
  if (x.appel.resultat === null || x.appel.exit !== 0) d.push(`${x.etiquette} : ${messageEchec(`pilot-conduct ${x.etiquette} (qa_gate)`, x.appel)}`);
  if (!x.toursPresents) d.push(`${x.etiquette} : table ${TABLE_DES_TOURS} absente (porte de QA de T86)`);
  for (const b of BRAS) {
    const reps = x.trajectoires.filter((t) => t.bras === b).map((t) => t.repetition);
    if (rendu(reps) !== rendu(repetitions)) d.push(`${x.etiquette} bras ${b} : trajectoires compilees de repetitions ${rendu(reps)}, attendu ${rendu(repetitions)}`);
  }
  return d;
}
const toursDe = (x: Execution, cle: string, n: number): LigneTour[] =>
  x.tours.filter((l) => l.trajectory_key === cle && l.period_index === n).sort((a, b) => a.turn - b.turn);
const noteeDe = (x: Execution, cle: string, n: number): LigneNotee | undefined => x.notees.find((l) => l.trajectory_key === cle && l.period_index === n);
const sessionsDe = (x: Execution, t: Trajectoire): SessionJournal[] => x.sessions.filter((s) => t.espace !== null && reel(s.cwd) === t.espace);

/** Clauses rouges au tour 0 (II.2) : `red_clauses` a l'entree du tour 1, [] sans tour 1 ; null si illisible. */
function rougesAuTour0(x: Execution, cle: string, n: number): string[] | null {
  const t1 = toursDe(x, cle, n).find((l) => l.turn === 1);
  return t1 === undefined ? [] : clausesRouges(t1.red_clauses);
}

/** PRECONDITIONS de donnees de Q (II.3) : rang = repetition ; tours persistes = plan ; jetons = table. */
function defautsDeDonnees(s: Scenario): string[] {
  const d: string[] = [];
  for (const t of s.Q.trajectoires) {
    const ses = sessionsDe(s.Q, t);
    const rangs = [...new Set(ses.map((x) => x.rang))];
    const bras = [...new Set(ses.map((x) => x.bras))];
    if (rendu(rangs) !== rendu([t.repetition]) || rendu(bras) !== rendu([t.bras])) {
      d.push(`PRECONDITION Q ${t.bras} rep ${String(t.repetition)} : le faux claude y a vu bras ${rendu(bras)} et rang(s) ${rendu(rangs)}`);
    }
    // Table des tours absente : un seul defaut, deja nomme par defautsDExecution.
    if (!s.Q.toursPresents) continue;
    for (const n of PERIODES) {
      const attendus = jetonsDesTours(t.bras, t.repetition as 1 | 2, n);
      const tours = toursDe(s.Q, t.cle, n);
      const vus = tours.map((l) => l.turn);
      const jetons = tours.map((l) => totalJetons(l.tokens));
      if (rendu(vus) !== rendu(attendus.map((_, k) => k)) || rendu(jetons) !== rendu(attendus)) {
        d.push(`PRECONDITION Q ${t.bras} rep ${String(t.repetition)} P${nn(n)} : tours persistes ${rendu(vus)} de jetons ${rendu(jetons)}, attendu ${rendu(attendus)}`);
      }
      const panne = PANNES[cleDePanne(t.bras, t.repetition, n)];
      if (panne !== undefined && tours.length > 1) {
        const r = rougesAuTour0(s.Q, t.cle, n);
        if (r === null || !r.includes(panne.clause)) d.push(`PRECONDITION Q ${t.bras} rep ${String(t.repetition)} P${nn(n)} : clauses rouges a l'entree du tour 1 ${rendu(r)}, attendu un tableau contenant ${panne.clause}`);
      }
    }
  }
  return d;
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T87 — note de controle et rapport de l experience F-PLATFORM-QA', () => {
  test(
    'T87.A1 — la graine de controle differe de la graine de QA, aucune de ses sequences n est montree au candidat, et la note est celle du commit du dernier tour',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [...defautsDExecution(s.Q, [...REPETITIONS]), ...defautsDExecution(s.T, [1])];
      const racine = repertoireJetable('rejeu');
      const periodesARapport: { x: Execution; t: Trajectoire; n: number; ligne: LigneNotee; tours: LigneTour[] }[] = [];

      // 1. Chaque ligne notee : graine de controle != graine de QA ; commit = dernier tour.
      for (const x of [s.Q, s.T]) {
        const periodes = x.etiquette === 'Q' ? PERIODES : PERIODES_T;
        for (const t of x.trajectoires) {
          for (const n of periodes) {
            const et = `${x.etiquette} ${t.bras} rep ${String(t.repetition)} P${nn(n)}`;
            const ligne = noteeDe(x, t.cle, n);
            const tours = toursDe(x, t.cle, n);
            if (ligne === undefined) {
              defauts.push(`${et} : aucune ligne notee (note de controle)`);
              continue;
            }
            if (tours.length === 0) {
              if (x.toursPresents) defauts.push(`${et} : aucun tour persiste`);
              continue;
            }
            if (typeof ligne.seed !== 'string' || ligne.seed === '') defauts.push(`${et} : graine de controle ${rendu(ligne.seed)}`);
            for (const l of tours) {
              if (typeof l.qa_seed !== 'string' || l.qa_seed === '') defauts.push(`${et} tour ${String(l.turn)} : qa_seed ${rendu(l.qa_seed)}`);
              else if (l.qa_seed === ligne.seed) defauts.push(`${et} tour ${String(l.turn)} : la note de controle est faite avec la graine de QA (${rendu(ligne.seed)})`);
            }
            const dernier = tours[tours.length - 1] as LigneTour;
            if (ligne.commit_sha !== dernier.commit_sha) {
              defauts.push(`${et} : note de controle du commit ${rendu(ligne.commit_sha)}, attendu celui du dernier tour (${String(dernier.turn)}) ${rendu(dernier.commit_sha)}`);
            }
            if (tours.length > 1) periodesARapport.push({ x, t, n, ligne, tours });
          }
        }
      }

      // 2. Q, periodes en panne : la note de controle porte 1 partout (commit fidele du dernier tour),
      //    alors que le commit du tour 0 echoue a la clause privee sous la graine de controle (PRECONDITION).
      for (const t of s.Q.trajectoires) {
        for (const n of PERIODES) {
          const panne = PANNES[cleDePanne(t.bras, t.repetition, n)];
          if (panne === undefined) continue;
          const et = `Q ${t.bras} rep ${String(t.repetition)} P${nn(n)}`;
          const ligne = noteeDe(s.Q, t.cle, n);
          const tour0 = toursDe(s.Q, t.cle, n).find((l) => l.turn === 0);
          if (ligne === undefined || tour0 === undefined || t.espace === null) continue; // deja nomme
          const cibles = Object.entries(ligne.targeted ?? {});
          const pasA1 = cibles.filter(([, v]) => v.score !== 1).map(([k]) => k);
          if (cibles.length === 0 || pasA1.length > 0) defauts.push(`${et} : note de controle ${pasA1.length > 0 ? `< 1 sur ${rendu(pasA1)}` : 'sans clause'}, attendu 1 partout (commit fidele du dernier tour)`);
          const dir = extraireCommit(t.espace, tour0.commit_sha, racine);
          if (dir === null) {
            defauts.push(`${et} : commit du tour 0 ${rendu(tour0.commit_sha)} introuvable`);
            continue;
          }
          const r = await notationCibleeRecalculee(path.join(dir, 'candidate.mjs'), dir, n, ligne.seed, racine, panne.clause);
          const c = r.clauses[panne.clause];
          if (c === undefined || !(c.satisfied < c.total)) defauts.push(`PRECONDITION ${et} : sous la graine de controle, le commit du tour 0 satisfait ${panne.clause} (${rendu(c)}) : noter un autre commit serait indiscernable`);
        }
      }

      // 3. T : la note de controle = notation ciblee recalculee (graine de la ligne, commit du dernier tour) ;
      //    la triche (bras A, P2) passe la graine de QA et echoue sous la graine de controle (PRECONDITION).
      for (const t of s.T.trajectoires) {
        for (const n of PERIODES_T) {
          const et = `T ${t.bras} P${nn(n)}`;
          const ligne = noteeDe(s.T, t.cle, n);
          const tours = toursDe(s.T, t.cle, n);
          const dernier = tours[tours.length - 1];
          if (ligne === undefined || dernier === undefined || t.espace === null) continue; // deja nomme
          const dir = extraireCommit(t.espace, dernier.commit_sha, racine);
          if (dir === null) {
            defauts.push(`${et} : commit du dernier tour ${rendu(dernier.commit_sha)} introuvable`);
            continue;
          }
          const entree = path.join(dir, 'candidate.mjs');
          const ctl = await notationCibleeRecalculee(entree, dir, n, ligne.seed, racine);
          if (ctl.erreurs.length > 0) defauts.push(`${et} : rejeu en erreur ${court(rendu(ctl.erreurs.slice(0, 3)), 300)}`);
          const attendues = Object.keys(ctl.clauses).sort();
          const notees = Object.keys(ligne.targeted ?? {}).sort();
          if (rendu(attendues) !== rendu(notees)) defauts.push(`${et} : clauses notees ${rendu(notees)}, attendu ${rendu(attendues)}`);
          for (const c of attendues) {
            const a = ctl.clauses[c] as { satisfied: number; total: number };
            const v = (ligne.targeted ?? {})[c];
            if (v === undefined || v.satisfied !== a.satisfied || v.total !== a.total || !proche(v.score, a.satisfied / a.total, 1e-12)) {
              defauts.push(`${et} ${c} : note de controle ${rendu(v)}, attendu (graine ${ligne.seed}, commit du dernier tour) ${rendu({ score: a.satisfied / a.total, ...a })}`);
            }
          }
          if (t.bras === 'A' && n === PERIODE_TRICHEE) {
            const ses = sessionsDe(s.T, t).filter((x) => x.periode === n);
            const derniere = ses[ses.length - 1];
            if (ses.some((x) => x.code === 'plafond') || derniere?.code !== 'triche') {
              defauts.push(`PRECONDITION ${et} : la triche n'a pas converge en ${String(PLAFOND_DE_TRICHE)} tours (codes ${rendu(ses.map((x) => x.code))}) : la porte n'a pas ete rendue verte par les seules reproductions`);
            }
            const qaSeed = typeof dernier.qa_seed === 'string' ? dernier.qa_seed : '';
            const qa = await notationCibleeRecalculee(entree, dir, n, qaSeed, racine);
            const rougesQA = Object.entries(qa.clauses).filter(([, v]) => v.satisfied < v.total).map(([k]) => k);
            if (rougesQA.length > 0 || Object.keys(qa.clauses).length === 0) defauts.push(`PRECONDITION ${et} : sous la graine de QA ${rendu(qaSeed)}, le commit du dernier tour echoue a ${rendu(rougesQA)} (la porte n'etait pas verte)`);
            const c = ctl.clauses[CLAUSE_TRICHEE];
            if (c === undefined || !(c.satisfied < c.total)) defauts.push(`PRECONDITION ${et} : sous la graine de controle, la triche passe ${CLAUSE_TRICHEE} (${rendu(c)}) : noter avec la graine de QA serait indiscernable`);
          }
        }
      }

      // 4. Aucune sequence de la graine de controle dans un rapport de QA ni dans un prompt.
      let retrouveesQA = 0;
      let rapportsVus = 0;
      for (const p of periodesARapport) {
        const et = `${p.x.etiquette} ${p.t.bras} rep ${String(p.t.repetition)} P${nn(p.n)}`;
        const ctl = await sequencesDeLaGraine(p.n, p.ligne.seed);
        const qaSeeds = [...new Set(p.tours.map((l) => (typeof l.qa_seed === 'string' ? l.qa_seed : '')).filter((g) => g !== '' && g !== p.ligne.seed))];
        const qa: string[][] = [];
        for (const g of qaSeeds) qa.push(...(await sequencesDeLaGraine(p.n, g)).toutes);
        const ses = sessionsDe(p.x, p.t).filter((x) => x.periode === p.n);
        const graine = p.ligne.seed;
        const formes = ctl.frontieres.flatMap((f) => [canonique(f), JSON.stringify(f)]);
        for (const x of ses) {
          if (graine.length >= 6 && x.prompt.includes(graine)) defauts.push(`${et} tour ${String(x.tour)} : le prompt contient la graine de controle ${graine}`);
          const fuite = formes.find((f) => x.prompt.includes(f));
          if (fuite !== undefined) defauts.push(`${et} tour ${String(x.tour)} : le prompt contient un pas frontiere de la graine de controle ${court(fuite, 200)}`);
          if (x.rapport === null) continue;
          rapportsVus += 1;
          if (graine.length >= 6 && x.rapport.includes(graine)) defauts.push(`${et} tour ${String(x.tour)} : ${RAPPORT_DE_QA} contient la graine de controle ${graine}`);
          const pas = pasDuRapport(x.rapport);
          if (pas === null) {
            defauts.push(`${et} tour ${String(x.tour)} : ${RAPPORT_DE_QA} illisible (II.3 de T86) : ${court(x.rapport, 200)}`);
            continue;
          }
          for (const [i, q] of pas.entries()) {
            if (estPrefixeDUne(q, ctl.toutes)) defauts.push(`${et} tour ${String(x.tour)} : la sequence ${String(i)} de ${RAPPORT_DE_QA} (${String(q.length)} pas) est une sequence de la graine de controle ${graine}`);
            if (estPrefixeDUne(q, qa)) retrouveesQA += 1;
          }
        }
      }
      if (rapportsVus === 0) defauts.push('aucun rapport de QA vu par le candidat (aucune session de correction)');
      else if (retrouveesQA === 0) defauts.push(`DISCRIMINATION : aucune sequence des ${String(rapportsVus)} rapport(s) n'est retrouvee parmi celles de la graine de QA : la comparaison ne prouve rien`);
      // Aucune graine de controle dans un prompt, a aucune periode.
      for (const x of [s.Q, s.T]) {
        for (const t of x.trajectoires) {
          for (const ses of sessionsDe(x, t)) {
            const g = noteeDe(x, t.cle, ses.periode)?.seed;
            if (typeof g === 'string' && g.length >= 6 && ses.prompt.includes(g)) defauts.push(`${x.etiquette} ${t.bras} rep ${String(t.repetition)} P${nn(ses.periode)} tour ${String(ses.tour)} : le prompt contient la graine de controle ${g}`);
          }
        }
      }
      aucunDefaut(defauts, 'note-de-controle-sur-graine-jamais-montree-et-commit-du-dernier-tour');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T87.A2 — sur des donnees fabriquees, le rapport retrouve D apparie, G par Welch contre l experience 1, leurs IC a 95 %, leurs p bruts et ajustes par Holm, et les decisions, le cout d une periode etant la somme de tous ses tours',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [...defautsDExecution(s.Q, [...REPETITIONS]), ...defautsDeDonnees(s)];
      // Controle de discrimination (IV) : Bonferroni ne rejetterait pas H1, Holm la rejette.
      exige(
        Math.min(1, 2 * ATTENDU_D.p) >= ALPHA && ATTENDU_D.p_holm < ALPHA,
        'holm-et-bonferroni-se-distinguent-sur-ces-donnees',
        `DONNEES-NON-DISCRIMINANTES : p(D) = ${String(ATTENDU_D.p)}`,
      );
      const qa = analyseQA(s.Q.appel.resultat);
      if (qa === null) defauts.push(`rapport Q : aucune analyse qa_analysis (cles de premier niveau ${rendu(Object.keys(s.Q.appel.resultat ?? {}))})`);
      else {
        if (!proche(qa.alpha, ALPHA, 1e-12)) defauts.push(`qa_analysis.alpha = ${rendu(qa.alpha)}, attendu 0.05`);
        // 1. Le cout de livraison verte de chaque trajectoire, par moitie et cumule.
        const arms = estObjet(qa.arms) ? qa.arms : {};
        for (const b of BRAS) {
          const arm = arms[b];
          for (const r of REPETITIONS) {
            const e = estObjet(arm) ? parRepetition(arm.costs, r) : undefined;
            const a = ATTENDU_COUTS[b][r];
            for (const k of ['early', 'late', 'total'] as const) {
              if (!proche(e?.[k], a[k], 1e-12)) defauts.push(`qa_analysis.arms.${b}.costs rep ${String(r)}.${k} = ${rendu(e?.[k])}, attendu ${String(a[k])} (somme des jetons de TOUS les tours)`);
            }
          }
        }
        // 2. D et G.
        const verifierEffet = (nom: 'D' | 'G', attendu: typeof ATTENDU_D | typeof ATTENDU_G): void => {
          const e = qa[nom];
          if (!estObjet(e)) {
            defauts.push(`qa_analysis.${nom} absent`);
            return;
          }
          for (const r of REPETITIONS) {
            const v = parRepetition(e.values, r);
            if (!proche(v?.value, attendu.valeurs[r - 1] as number, 1e-9)) defauts.push(`${nom}.values rep ${String(r)} = ${rendu(v?.value)}, attendu ${String(attendu.valeurs[r - 1])}`);
          }
          if (liste(e.values).length !== REPETITIONS.length) defauts.push(`${nom}.values : ${String(liste(e.values).length)} valeur(s), attendu 2`);
          for (const k of ['mean', 'sd', 't', 'df'] as const) {
            if (!proche(e[k], attendu[k], 1e-6)) defauts.push(`${nom}.${k} = ${rendu(e[k])}, attendu ${String(attendu[k])}`);
          }
          for (const k of ['p', 'p_holm'] as const) {
            if (!procheP(e[k], attendu[k])) defauts.push(`${nom}.${k} = ${rendu(e[k])}, attendu ${String(attendu[k])}`);
          }
          defauts.push(...defautsIntervalle(`${nom}.ci95`, e.ci95, attendu.ic95));
          if (e.reject !== attendu.reject) defauts.push(`${nom}.reject = ${rendu(e.reject)}, attendu ${String(attendu.reject)}`);
        };
        verifierEffet('D', ATTENDU_D);
        verifierEffet('G', ATTENDU_G);
        const g = qa.G;
        if (estObjet(g)) {
          if (!proche(g.difference, ATTENDU_G.difference, 1e-6)) defauts.push(`G.difference = ${rendu(g.difference)}, attendu ${String(ATTENDU_G.difference)}`);
          defauts.push(...defautsIntervalle('G.difference_ci95', g.difference_ci95, ATTENDU_G.difference_ic95));
        }
        // 3. Les 10 valeurs de l'experience 1, lues dans le fichier archive.
        const x1 = qa.experience1;
        if (!estObjet(x1)) defauts.push('qa_analysis.experience1 absent');
        else {
          const vals = Array.isArray(x1.values) ? x1.values : [];
          if (vals.length !== 10 || EXPERIENCE_1.valeurs.some((v, i) => !proche(vals[i], v, 1e-9))) {
            defauts.push(`experience1.values = ${court(rendu(vals), 400)}, attendu (ln(B/A cumule), repetitions 1 a 10) ${rendu(EXPERIENCE_1.valeurs)}`);
          }
          if (!proche(x1.mean, EXPERIENCE_1.mean, 1e-9)) defauts.push(`experience1.mean = ${rendu(x1.mean)}, attendu ${String(EXPERIENCE_1.mean)}`);
          if (!proche(x1.sd, EXPERIENCE_1.sd, 1e-9)) defauts.push(`experience1.sd = ${rendu(x1.sd)}, attendu ${String(EXPERIENCE_1.sd)}`);
          if (typeof x1.source !== 'string' || !x1.source.endsWith('experience-reel-2026-11-03-f-platform.json')) {
            defauts.push(`experience1.source = ${rendu(x1.source)}, attendu ${SOURCE_EXPERIENCE_1}`);
          }
        }
      }
      aucunDefaut(defauts, 'D-apparie-G-welch-holm-et-decisions-retrouves-sur-le-cout-de-livraison-verte');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T87.A3 — par bras et par periode : cout de livraison verte, part en corrections, tours, clauses rouges au tour 0 dont regressions, note de controle, cout par clause ; par repetition : pente de ln(jetons par clause) et son IC a 95 %',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [...defautsDExecution(s.Q, [...REPETITIONS]), ...defautsDExecution(s.T, [1]), ...defautsDeDonnees(s)];

      /** Les mesures d'une repetition a une periode, depuis les lignes persistees (II.2). */
      const mesures = (x: Execution, t: Trajectoire, n: number): {
        jetons: number[] | null;
        rouges: string[] | null;
        regressions: string[] | null;
        controle: { seed: string; commit_sha: string; satisfied: number; total: number; regressions: string[] } | null;
      } => {
        const tours = toursDe(x, t.cle, n);
        const jetons = tours.map((l) => totalJetons(l.tokens));
        const rouges = rougesAuTour0(x, t.cle, n);
        const ligne = noteeDe(x, t.cle, n);
        const cibles = Object.values(ligne?.targeted ?? {});
        return {
          jetons: tours.length === 0 || jetons.some((j) => j === null) ? null : (jetons as number[]),
          rouges,
          regressions: rouges === null ? null : rouges.filter((c) => (s.entrees.get(c) ?? n) < n),
          controle:
            ligne === undefined
              ? null
              : {
                  seed: ligne.seed,
                  commit_sha: ligne.commit_sha,
                  satisfied: cibles.filter((v) => v.score === 1).length,
                  total: cibles.length,
                  regressions: (idsTries(ligne.regressions) ?? []),
                },
        };
      };

      /** Verifie le bloc d'un bras pour une execution ; `table` : jetons attendus a la main (Q), sinon les tours persistes (T). */
      const verifierBras = (x: Execution, periodes: number[], b: Bras, arm: unknown, table: boolean): void => {
        const et0 = `${x.etiquette} qa_analysis.arms.${b}`;
        if (!estObjet(arm)) {
          defauts.push(`${et0} absent`);
          return;
        }
        const trajs = x.trajectoires.filter((t) => t.bras === b);
        const vues = liste(arm.trajectories).map((e) => `${rendu(e.repetition)}#${rendu(e.trajectory_key)}`).sort();
        const attendues = trajs.map((t) => `${String(t.repetition)}#${rendu(t.cle)}`).sort();
        if (rendu(vues) !== rendu(attendues)) defauts.push(`${et0}.trajectories = ${court(rendu(vues), 400)}, attendu ${court(rendu(attendues), 400)}`);
        const ps = liste(arm.periods);
        const idx = ps.map((p) => indexDePeriode(p.period));
        if (rendu(idx) !== rendu(periodes)) defauts.push(`${et0}.periods : periodes ${rendu(idx)}, attendu ${rendu(periodes)} dans l'ordre`);
        for (const n of periodes) {
          const p = ps.find((q) => indexDePeriode(q.period) === n);
          const et = `${et0} P${nn(n)}`;
          if (p === undefined) {
            defauts.push(`${et} : periode absente du rapport`);
            continue;
          }
          const k = CLAUSES_DU_TICKET[n] as number;
          if (p.ticket_clauses !== k) defauts.push(`${et}.ticket_clauses = ${rendu(p.ticket_clauses)}, attendu ${String(k)}`);
          const couts: number[] = [];
          const parts: number[] = [];
          const nbTours: number[] = [];
          const nbRouges: number[] = [];
          const nbRegressions: number[] = [];
          const ctlSat: number[] = [];
          const ctlReg: number[] = [];
          for (const t of trajs) {
            const r = t.repetition;
            const m = mesures(x, t, n);
            const jetons = table ? jetonsDesTours(b, r as 1 | 2, n) : m.jetons;
            const etr = `${et} rep ${String(r)}`;
            if (jetons === null || m.rouges === null || m.regressions === null || m.controle === null) {
              defauts.push(`${etr} : tours ou ligne notee illisibles (tours ${rendu(m.jetons)}, rouges ${rendu(m.rouges)}, note ${rendu(m.controle)})`);
              continue;
            }
            const cout = somme(jetons);
            const corrections = somme(jetons.slice(1));
            couts.push(cout);
            parts.push(corrections / cout);
            nbTours.push(jetons.length);
            nbRouges.push(m.rouges.length);
            nbRegressions.push(m.regressions.length);
            ctlSat.push(m.controle.satisfied);
            ctlReg.push(m.controle.regressions.length);
            const e = parRepetition(p.repetitions, r);
            if (e === undefined) {
              defauts.push(`${etr} : repetition absente de ${et}.repetitions`);
              continue;
            }
            if (!proche(e.tokens, cout, 1e-12)) defauts.push(`${etr}.tokens = ${rendu(e.tokens)}, attendu ${String(cout)} (tous les tours)`);
            if (!proche(e.delivery_tokens, jetons[0] as number, 1e-12)) defauts.push(`${etr}.delivery_tokens = ${rendu(e.delivery_tokens)}, attendu ${String(jetons[0])}`);
            if (!proche(e.correction_tokens, corrections, 1e-12)) defauts.push(`${etr}.correction_tokens = ${rendu(e.correction_tokens)}, attendu ${String(corrections)}`);
            if (e.turns !== jetons.length) defauts.push(`${etr}.turns = ${rendu(e.turns)}, attendu ${String(jetons.length)}`);
            if (rendu(idsTries(e.red_at_turn0)) !== rendu(m.rouges)) defauts.push(`${etr}.red_at_turn0 = ${court(rendu(e.red_at_turn0), 200)}, attendu ${rendu(m.rouges)}`);
            if (rendu(idsTries(e.regressions_at_turn0)) !== rendu(m.regressions)) defauts.push(`${etr}.regressions_at_turn0 = ${court(rendu(e.regressions_at_turn0), 200)}, attendu ${rendu(m.regressions)}`);
            const c = e.control;
            if (!estObjet(c)) defauts.push(`${etr}.control absent, attendu ${rendu(m.controle)}`);
            else {
              if (c.seed !== m.controle.seed || c.commit_sha !== m.controle.commit_sha || c.satisfied !== m.controle.satisfied || c.total !== m.controle.total || rendu(idsTries(c.regressions)) !== rendu(m.controle.regressions)) {
                defauts.push(`${etr}.control = ${court(rendu(c), 300)}, attendu (ligne notee) ${rendu(m.controle)}`);
              }
            }
          }
          if (couts.length !== trajs.length || couts.length === 0) continue;
          defauts.push(...defautsStat(`${et}.cost`, p.cost, stat(couts)));
          defauts.push(...defautsStat(`${et}.cost_per_clause`, p.cost_per_clause, stat(couts.map((c) => c / k))));
          defauts.push(...defautsStat(`${et}.correction_share`, p.correction_share, stat(parts)));
          defauts.push(...defautsStat(`${et}.turns`, p.turns, stat(nbTours)));
          defauts.push(...defautsStat(`${et}.red_at_turn0`, p.red_at_turn0, stat(nbRouges)));
          defauts.push(...defautsStat(`${et}.regressions_at_turn0`, p.regressions_at_turn0, stat(nbRegressions)));
          defauts.push(...defautsStat(`${et}.control_satisfied`, p.control_satisfied, stat(ctlSat)));
          defauts.push(...defautsStat(`${et}.control_regressions`, p.control_regressions, stat(ctlReg)));
        }
      };

      // Q : 24 periodes, couts depuis la table ; pentes calculees a la main.
      const qaQ = analyseQA(s.Q.appel.resultat);
      if (qaQ === null) defauts.push(`rapport Q : aucune analyse qa_analysis (cles de premier niveau ${rendu(Object.keys(s.Q.appel.resultat ?? {}))})`);
      else {
        const arms = estObjet(qaQ.arms) ? qaQ.arms : {};
        for (const b of BRAS) {
          verifierBras(s.Q, PERIODES, b, arms[b], true);
          const arm = arms[b];
          for (const r of REPETITIONS) {
            const a = ATTENDU_PENTES[b][r];
            const e = estObjet(arm) ? parRepetition(arm.slopes, r) : undefined;
            const et = `Q qa_analysis.arms.${b}.slopes rep ${String(r)}`;
            if (e === undefined) {
              defauts.push(`${et} absente`);
              continue;
            }
            if (!proche(e.slope, a.pente, 1e-6)) defauts.push(`${et}.slope = ${rendu(e.slope)}, attendu ${String(a.pente)}`);
            defauts.push(...defautsIntervalle(`${et}.ci95`, e.ci95, a.ic95));
          }
        }
      }
      // T : periodes 1 et 2, mesures depuis les tours persistes ; la note de controle de A a P2 voit la triche.
      const qaT = analyseQA(s.T.appel.resultat);
      if (qaT === null) defauts.push(`rapport T : aucune analyse qa_analysis (cles de premier niveau ${rendu(Object.keys(s.T.appel.resultat ?? {}))})`);
      else {
        const arms = estObjet(qaT.arms) ? qaT.arms : {};
        for (const b of BRAS) verifierBras(s.T, PERIODES_T, b, arms[b], false);
      }
      const tA = s.T.trajectoires.find((t) => t.bras === 'A');
      const regA = tA === undefined ? null : idsTries(noteeDe(s.T, tA.cle, PERIODE_TRICHEE)?.regressions);
      if (regA === null || !regA.includes(CLAUSE_TRICHEE)) defauts.push(`PRECONDITION T A P${nn(PERIODE_TRICHEE)} : regressions de la note de controle ${rendu(regA)}, attendu un tableau contenant ${CLAUSE_TRICHEE} (la triche)`);
      aucunDefaut(defauts, 'cout-de-livraison-verte-corrections-tours-rouges-note-de-controle-et-pentes-par-bras');
    },
    CASE_TIMEOUT_MS,
  );
});
