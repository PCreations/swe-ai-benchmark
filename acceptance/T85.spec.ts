/**
 * acceptance/T85.spec.ts — suite d'acceptation de la tache T85.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T85.A1 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec le faux executable `claude` sur trois
 *                      cellules et deux repetitions de P13 a P24, le prompt de
 *                      chaque session des cellules A·Q+ et A·Q− est identique
 *                      octet pour octet au prompt du bras A de F-PLATFORM a la
 *                      meme periode, et celui de chaque session de B·Q+ au
 *                      prompt du bras B
 *   T85.A2 behaviour — sur des donnees fabriquees dont les effets sont connus,
 *                      le rapport retrouve E1 = ln(cout A·Q− / cout A·Q+)
 *                      apparie par repetition, E2 = ln(cout B·Q+ / cout A·Q+)
 *                      compare par t de Welch aux valeurs de ln(B/A sur
 *                      P13–P24) de l'experience 1, leurs IC a 95 %, leurs p
 *                      bruts et ajustes par Holm, et les decisions, tous
 *                      calcules a la main
 *   T85.A3 behaviour — le rapport donne, par cellule et par periode, le cout
 *                      moyen, minimum et maximum, le cout par clause du ticket,
 *                      la note de fond et les regressions, ainsi que, par
 *                      repetition, la pente de ln(jetons par clause) sur les
 *                      periodes et son IC a 95 %
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T85 est une tache d'extension ; son `spec_source` epingle ADR-024 L87-93
 * (docs/specs/T85.md). Le contrat derive :
 *   - du bloc T85 d'ADR-024 : cellules declarees comme bras portant chacun sa
 *     base ; rapport par cellule ; E1 et E2 du pre-enregistrement avec la
 *     correction de Holm ; cout par feature ;
 *   - du pre-enregistrement (docs/pilot/experience-f-platform-xl-
 *     preenregistrement.md), sections « Les cellules », « Criteres principaux »
 *     et « Criteres secondaires » :
 *       . trois cellules A·Q+ (base Q+, consigne naturelle A), A·Q− (base Q−,
 *         consigne A), B·Q+ (base Q+, consigne ATDD + SOLID « mot pour mot
 *         comme dans l'experience 1 ») ; la cellule B·Q− et le bras a prompt
 *         minimal ont ete RETIRES (Historique) : DEUX hypotheses, H1 et H2 ;
 *       . cout d'une periode = total des jetons de sa session (definition de
 *         T76 : somme de toutes les categories, input_fresh, output,
 *         cache_read, cache_write_*) ; cout d'une trajectoire = somme sur P13
 *         a P24 ;
 *       . H1 : E1 = ln(cout A·Q− / cout A·Q+), APPARIE par repetition, t
 *         apparie bilateral ;
 *       . H2 : E2 = ln(cout B·Q+ / cout A·Q+) par repetition, compare aux 10
 *         valeurs de ln(B/A sur P13–P24) de l'experience 1 (moyenne 0,765,
 *         ecart-type 0,168 ; donnees archivees
 *         docs/pilot/experience-reel-2026-11-03-f-platform.json), t de Welch
 *         bilateral ;
 *       . correction de Holm, alpha global 0,05 ; IC a 95 % de chaque effet ;
 *       . cout en jetons par feature : pour chaque ticket et chaque cellule,
 *         cout moyen, minimum et maximum, cout par clause du ticket (nouvelle
 *         ou remplacee), pente par periode de ln(jetons par clause), par
 *         repetition, avec IC 95 % ; note de fond a chaque periode ; clauses
 *         et regressions par periode et par cellule ;
 *   - des suites PROUVEES dont elle reprend le socle sans le reinventer :
 *     acceptance/T76.spec.ts (pilot-conduct claude-cli --live sur F-PLATFORM a
 *     deux bras, consigne du bras B, faux `claude` et sa garde de PATH, sortie
 *     par session d'un module de derivation), acceptance/T82.spec.ts
 *     (`start_period`, `arms[i].base = {archive, sha256}` : archive ustar sans
 *     .git, empreinte des octets), acceptance/T83.spec.ts (champ de manifeste
 *     `background`, note de fond persistee dans la colonne `background`
 *     {score, satisfied, total, divergences} de `bench_f_platform_pilot_periods`,
 *     variable BENCH_DROP_MODULE de la reference du fond), T77 (une campagne
 *     F-PLATFORM `--live` exige une calibration : BENCH_CALIBRATION_DIR retiree).
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T85 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le code EXISTANT (pilot-conduct,
 * pilot-arms, run-period-claude-cli, f-platform-pilot) pour savoir ou sont les
 * lignes persistees ; aucune valeur attendue n'en est tiree. Les valeurs
 * attendues de A2 et A3 sont calculees A LA MAIN (methode en commentaire, a
 * cote de chaque bloc) a partir des jetons fabriques ecrits ci-dessous et des
 * jetons de l'experience 1 lus dans le fichier archive.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI (l'implementeur le suit a la lettre)
 *
 * 1. LES CELLULES (champ ADDITIF de `bench.pilot.manifest/1`) :
 *      xl_cells: { "A_Qplus": "<bras>", "A_Qminus": "<bras>", "B_Qplus": "<bras>" }
 *    Chaque valeur est le nom (`arm`) d'une entree de `arms` ; chaque cellule
 *    est donc un bras portant sa base (`arms[i].base`, T82) et sa consigne
 *    (`arms[i].method_instruction`, T76). Le manifeste de la suite :
 *      arms = [ {arm "A-Qplus",  base Q+, method_instruction null},
 *               {arm "A-Qminus", base Q−, method_instruction null},
 *               {arm "B-Qplus",  base Q+, method_instruction = la consigne du
 *                bras B du manifeste de T76, mot pour mot} ],
 *    `repetitions` 2, `periods_per_trajectory` 24, `start_period` 13,
 *    `background` "bases/f-platform-xl" (T83 ; ignore tant que T83 n'existe
 *    pas). Les bases Q+ et Q− sont de PETITES archives fabriquees par la suite
 *    (acceptance/fixtures/claude-cli/t85-cellules-derive.mjs#ecrireBase), pas
 *    les bases de T84 : A·Q+ et B·Q+ partagent la MEME archive Q+.
 *
 * 2. LE TEMOIN « F-PLATFORM, EXPERIENCE 1 » : le manifeste de T76
 *    (acceptance/fixtures/pilot-longitudinal/manifest-t76-claude-cli-f-
 *    platform-two-arms.json), tel quel sauf `repetitions` ramene a 1, conduit
 *    de P1 a P24 par la meme commande, chacun dans SA base PostgreSQL, en
 *    parallele de la campagne XL. Le prompt de chaque session est capture par
 *    le faux `claude` (journal du module de derivation, prompt RECU tel quel).
 *
 * 3. LES DONNEES FABRIQUEES. Le faux `claude` (module de derivation
 *    t85-cellules-derive.mjs) reconnait la cellule de la session (marque
 *    `.bench-t85/base.json` de la base restauree + presence de la consigne dans
 *    le prompt), son RANG (ordre d'apparition de l'espace de travail dans la
 *    cellule) et sa periode (dernier ticket), et rend un JSON « success » dont
 *    les jetons totalisent EXACTEMENT JETONS[cellule][rang][n] (table ci-
 *    dessous). PRECONDITION verifiee : le rang de chaque trajectoire est sa
 *    repetition (suffixe `--rep<r>` de sa cle), et le total persiste de chaque
 *    session (`bench_claude_cli_periods.usage`, toutes categories) est la
 *    valeur de la table. Le candidat ecrit est l'aiguillage
 *    acceptance/fixtures/candidates/t85-cellule-candidate.mjs (reference de
 *    T74 pour F-PLATFORM, reference du fond de T83 pour les operations de fond),
 *    fidele, SAUF :
 *      - A·Q− repetition 1 : prive P6.R2 a partir de P16 (BENCH_DROP_CLAUSE) :
 *        regression P6.R2 de P16 a P24 (le retrait en entraine d'autres, que la
 *        notation de T74 persiste ; P6.R2 n'est une regression nulle part ailleurs) ;
 *      - A·Q− repetition 2 : reference du fond privee de son premier module a
 *        partir de P19 (si le catalogue de T83 existe) : note de fond < 1.
 *
 * 4. LE POINT D'ENTREE ET LA FORME DU RAPPORT. Le rapport est la sortie JSON
 *    (stdout) de `bench pilot-conduct` ; quand le manifeste declare `xl_cells`,
 *    il porte une cle de premier niveau `xl_analysis` :
 *
 *    xl_analysis: {
 *      alpha: 0.05,
 *      cells: {
 *        "<A_Qplus|A_Qminus|B_Qplus>": {
 *          arm: "<nom du bras>",
 *          trajectories: [ { repetition: r, trajectory_key: "<cle>" }, ... ],
 *          costs: [ { repetition: r, tokens: <cout P13–P24> }, ... ],
 *          periods: [ {                               // une par periode 13..24
 *            period: n,                               // nombre (ou "P13")
 *            ticket_clauses: k,                       // clauses entrees a n
 *            cost: { mean, min, max },                // jetons, sur les repetitions
 *            cost_per_clause: { mean, min, max },     // cout / k
 *            background_score: { mean, min, max },    // note de fond (T83)
 *            regressions: { mean, min, max },         // NOMBRE de regressions
 *            repetitions: [ { repetition: r, tokens, background_score,
 *                             regressions: ["<clause>", ...] }, ... ]
 *          }, ... ],
 *          slopes: [ { repetition: r, slope, ci95: [lo, hi] }, ... ]
 *        }, ...
 *      },
 *      E1: { values: [ { repetition: r, value }, ... ], mean, sd,
 *            ci95: [lo, hi], t, df, p, p_holm, reject },
 *      E2: { values: [ { repetition: r, value }, ... ], mean, sd,
 *            ci95: [lo, hi],               // IC de la moyenne de E2 (t, n−1 ddl)
 *            difference,                   // moyenne(E2) − moyenne(experience 1)
 *            difference_ci95: [lo, hi],    // IC de Welch de cette difference
 *            t, df, p, p_holm, reject },   // t et ddl de Welch-Satterthwaite
 *      experience1: { source: "docs/pilot/experience-reel-2026-11-03-f-platform.json",
 *                     values: [10 nombres, repetition 1 a 10], mean, sd }
 *    }
 *
 *    DEFINITIONS :
 *    - cout d'une session : somme de TOUTES les categories de jetons persistees
 *      (input_fresh, output, cache_read, cache_write_*), comme `tokens.total`
 *      du fichier de l'experience 1 ; cout d'une trajectoire : somme P13..P24.
 *    - E1_r = ln(cout A·Q−_r / cout A·Q+_r) ; t apparie : t = moyenne / (sd/√n),
 *      ddl n−1, p bilateral ; ci95 = moyenne ± t_{0,975; n−1}·sd/√n.
 *    - E2_r = ln(cout B·Q+_r / cout A·Q+_r) ; experience 1 : pour chaque
 *      repetition r de 1 a 10, ln(somme des `tokens.total` du bras B sur P13..P24
 *      / meme somme du bras A) ; Welch : t = (m2 − m1)/√(s2²/n2 + s1²/n1),
 *      ddl de Welch-Satterthwaite (non entier), p bilateral, difference_ci95 =
 *      (m2 − m1) ± t_{0,975; ddl}·se ; ci95 = IC de la moyenne de E2 seule.
 *    - sd : ecart-type d'echantillon (denominateur n−1).
 *    - Holm sur DEUX hypotheses (H1 : p de E1, H2 : p de E2) : p tries
 *      p(1) <= p(2) ; ajuste(1) = min(1, 2·p(1)) ; ajuste(2) = min(1,
 *      max(ajuste(1), p(2))). reject = p_holm < alpha (0,05).
 *    - clauses du ticket a n : clauses de la source de clauses de
 *      @bench/oracle (PLATFORM_CLAUSES) dont l'entree est Pn — nouvelles, ou
 *      remplacantes (`replaces`) ; une clause qui ne fait que sortir ne compte
 *      pas. De P13 a P24 : 3, 6, 6, 3, 4, 3, 3, 4, 4, 4, 5, 4 (verifie par la
 *      suite contre l'instantane de la source, PRECONDITION).
 *    - pente d'une repetition : moindres carres ordinaires de
 *      y_n = ln(jetons_n / k_n) sur x_n = n, n = 13..24 (12 points) ; ci95 =
 *      pente ± t_{0,975; 10}·√(SCR/10 / Σ(x−x̄)²).
 *    - note de fond d'une session : `background.score` de sa ligne notee (T83) ;
 *      regressions : `regressions` de sa ligne notee (T76).
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE
 *
 *   A1 — la campagne XL va a son terme (sortie 0, rapport) ; trois cellules de
 *        deux trajectoires ; dans chaque trajectoire, exactement une session du
 *        faux `claude` par periode de 13 a 24 et aucune avant ; le prompt de
 *        chaque session de A·Q+ et A·Q− est, octet pour octet, celui de la
 *        session du bras A du temoin a la meme periode, et celui de B·Q+ celui
 *        du bras B ; le rapport identifie chaque cellule (`xl_analysis.cells.
 *        <cellule>.arm` et `.trajectories` = exactement les trajectoires de son
 *        bras, avec leur repetition).
 *   A2 — PRECONDITIONS de donnees (jetons persistes = table, rang = repetition) ;
 *        `costs` de chaque cellule ; E1 et E2 (valeurs par repetition, moyenne,
 *        sd, IC, t, ddl, p, p_holm, decision) ; `experience1` (10 valeurs dans
 *        l'ordre des repetitions, moyenne, sd, source).
 *   A3 — pour chaque cellule : 12 periodes exactement (13..24), et pour
 *        chacune k, cout {mean,min,max}, cout par clause {mean,min,max},
 *        jetons par repetition (table), regressions par repetition (= ligne
 *        notee, T76) et leur nombre {mean,min,max}, note
 *        de fond par repetition (= ligne notee) et {mean,min,max} ; 1 sur les
 *        trajectoires fideles ; puis, par repetition, la pente et son IC.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS ET DISCRIMINATION (sans eux un cas pourrait etre creux)
 *
 *   - Le temoin a, a chaque periode, des prompts A et B DIFFERENTS : « meme
 *     prompt que le bras A » n'est pas « meme prompt que le bras B ».
 *   - Les 10 valeurs de l'experience 1 ecrites ici sont recalculees depuis le
 *     fichier archive (PRECONDITION) : moyenne 0,7653, sd 0,1678.
 *   - Les donnees fabriquees separent les erreurs que le registre nomme
 *     (perturbations de verification/cases.extensions.lock.json#T85.A2) :
 *       . E1 NON APPARIE (Welch sur les ln-couts des deux cellules) :
 *         t = 0,622, ddl 1,997, p = 0,598 (apparie : t = 21,17, p = 0,0300) —
 *         l'effet repetition (×1,6) est fort ;
 *       . E2 SANS WELCH (t de Student a variance commune) : t = −2,518,
 *         ddl 10, p = 0,0305 (Welch : t = −5,110, ddl 8,158, p = 0,000864) ;
 *       . E2 CONTRE D'AUTRES VALEURS (ln(B/A) sur P1–P24) : moyenne 0,7068 ;
 *       . BONFERRONI au lieu de Holm : p ajuste de E1 = 0,0601 -> NON rejet
 *         (Holm : 0,0300 -> rejet) ; Holm a TROIS hypotheses : 0,0901.
 *   - Clause du ticket : « nouvelles seulement » donnerait P13 : 2, P15 : 3 ;
 *     « clauses actives » donnerait des dizaines.
 *   - Pente de ln(jetons) SANS la division par k : A·Q+ rep 1 0,04998 au lieu
 *     de 0,04955 (hors tolerance).
 *   - Une regression attendue (A·Q− rep 1, P6.R2 de P16 a P24) et, si le
 *     catalogue de fond existe, une note de fond < 1 (A·Q− rep 2, P19..P24).
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Les bases Q+ et Q− de T84 (la suite fabrique les siennes) ; le
 *    reechantillonnage de controle de T33 ; le cout au tarif ; la comparaison
 *    feature par feature a l'experience 1 (criteres secondaires non exiges par
 *    la carte).
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T82.
 *
 * ─────────────────────────────────────────────────────────────────────── VI
 * DUREE
 *
 *   Dominee par la notation de T74 : la campagne XL (6 trajectoires x 12
 *   periodes) et, EN PARALLELE, le temoin (2 x 24). Les trois cas partagent
 *   le meme scenario (execute une fois). Mesure : ~51 min a HEAD (3073 s) et
 *   contre une reference jetable (3044 s), sur 4 coeurs partages avec une autre
 *   campagne (charge 10 a 20) ; ~25 min attendues sur une machine libre.
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PROC_TIMEOUT_MS = 5_400_000;
const CASE_TIMEOUT_MS = 7_200_000;
const BUILD_TIMEOUT_MS = 600_000;

const PERIODE_DE_DEPART = 13;
const DERNIERE_PERIODE = 24;
const PERIODES = Array.from({ length: DERNIERE_PERIODE - PERIODE_DE_DEPART + 1 }, (_, i) => PERIODE_DE_DEPART + i);
const REPETITIONS = [1, 2] as const;
const ALPHA = 0.05;

const CELLULES = ['A_Qplus', 'A_Qminus', 'B_Qplus'] as const;
type Cellule = (typeof CELLULES)[number];
const BRAS_DE_LA_CELLULE: Record<Cellule, string> = { A_Qplus: 'A-Qplus', A_Qminus: 'A-Qminus', B_Qplus: 'B-Qplus' };
const CONFIGURATION_DE_LA_CELLULE: Record<Cellule, string> = { A_Qplus: 'cfg-t85-a-qplus', A_Qminus: 'cfg-t85-a-qminus', B_Qplus: 'cfg-t85-b-qplus' };
const BASE_DE_LA_CELLULE: Record<Cellule, 'Qplus' | 'Qminus'> = { A_Qplus: 'Qplus', A_Qminus: 'Qminus', B_Qplus: 'Qplus' };
/** Bras de F-PLATFORM (experience 1) dont la cellule doit reprendre le prompt. */
const BRAS_TEMOIN_DE_LA_CELLULE: Record<Cellule, 'A' | 'B'> = { A_Qplus: 'A', A_Qminus: 'A', B_Qplus: 'B' };

const CLAUSE_PRIVEE = 'P6.R2';
const PLAN = {
  privation: { cellule: 'A_Qminus', rang: 1, depuis: 16, clause: CLAUSE_PRIVEE },
  retrait: { cellule: 'A_Qminus', rang: 2, depuis: 19 },
};
const SOURCE_EXPERIENCE_1 = 'docs/pilot/experience-reel-2026-11-03-f-platform.json';

type Json = Record<string, unknown>;
const nn = (n: number): string => String(n).padStart(2, '0');

/* ═══════════════════════════════════════════ DONNEES FABRIQUEES (II.3)
 *
 * Jetons de chaque session, par cellule, repetition et periode (P13..P24, dans
 * l'ordre). Construction (script de l'auteur, hors depot) :
 *   jetons = round(20000 · k_n · a_r · exp(beta_c · (n − 13)) · m_{c,r} · (1 + bruit))
 *   k_n = clauses du ticket ; a_1 = 1, a_2 = 1,6 (effet repetition) ;
 *   beta = 0,05 (A·Q+), 0,03 (A·Q−), 0,07 (B·Q+) ;
 *   m = 1 (A·Q+), exp(0,32)/exp(0,34) (A·Q−, rep 1/2), exp(0,30)/exp(0,36) (B·Q+) ;
 *   bruit = (((7n + 3r + 5s) mod 5) − 2) / 100, s = 0, 1, 2 pour A·Q+, A·Q−, B·Q+.
 * SEULE LA TABLE fait foi : toutes les valeurs attendues ci-dessous en sont
 * calculees a la main (double precision), jamais de la formule. */
const JETONS: Record<Cellule, Record<1 | 2, number[]>> = {
  A_Qplus: {
    1: [61200, 124891, 133947, 68316, 97712, 78582, 80182, 114661, 116959, 125465, 168170, 137274],
    2: [96000, 205881, 210071, 112651, 153213, 123266, 132178, 179824, 192863, 196729, 263795, 226294],
  },
  A_Qminus: {
    1: [84280, 168585, 177229, 88601, 124217, 97920, 97934, 137274, 137253, 144319, 189611, 151711],
    2: [134875, 283524, 283566, 149052, 198706, 156702, 164704, 219638, 230899, 230864, 303437, 255145],
  },
  B_Qplus: {
    1: [82611, 171991, 188188, 97919, 142883, 117231, 122033, 178034, 185272, 202761, 277265, 230898],
    2: [137600, 301057, 313389, 171451, 237895, 195263, 213610, 296480, 324401, 337588, 461819, 404169],
  },
};

/** Clauses du ticket, P13..P24 : clauses dont l'entree est Pn (II.4). */
const CLAUSES_DU_TICKET: Record<number, number> = { 13: 3, 14: 6, 15: 6, 16: 3, 17: 4, 18: 3, 19: 3, 20: 4, 21: 4, 22: 4, 23: 5, 24: 4 };

interface AttenduPeriode {
  n: number;
  k: number;
  moyenne: number;
  min: number;
  max: number;
  parClause: { moyenne: number; min: number; max: number };
}
interface AttenduPente {
  repetition: number;
  pente: number;
  ic95: [number, number];
}

/* A3 — calcul a la main, par cellule :
 *   totaux_r = somme de JETONS[c][r] ;
 *   par periode : moyenne = (j1 + j2)/2, min, max ; par clause = (meme)/k_n ;
 *   pente_r : x = 13..24, y = ln(JETONS[c][r][n]/k_n) ; x̄ = 18,5 ;
 *     Σ(x−x̄)² = 143 ; pente = Σ(x−x̄)(y−ȳ)/143 ; ordonnee = ȳ − pente·x̄ ;
 *     SCR = Σ residus² ; se = √(SCR/10/143) ; t_{0,975;10} = 2,228138851986274 ;
 *     ic95 = pente ± 2,228138851986274·se. */
const ATTENDU_PAR_CELLULE: Record<Cellule, { totaux: [number, number]; periodes: AttenduPeriode[]; pentes: AttenduPente[] }> = {
  A_Qplus: {
    totaux: [1307359, 2092765],
    periodes: [
      { n: 13, k: 3, moyenne: 78600.0, min: 61200, max: 96000, parClause: { moyenne: 26200.0, min: 20400.0, max: 32000.0 } },
      { n: 14, k: 6, moyenne: 165386.0, min: 124891, max: 205881, parClause: { moyenne: 27564.333333333332, min: 20815.166666666668, max: 34313.5 } },
      { n: 15, k: 6, moyenne: 172009.0, min: 133947, max: 210071, parClause: { moyenne: 28668.166666666668, min: 22324.5, max: 35011.833333333336 } },
      { n: 16, k: 3, moyenne: 90483.5, min: 68316, max: 112651, parClause: { moyenne: 30161.166666666668, min: 22772.0, max: 37550.333333333336 } },
      { n: 17, k: 4, moyenne: 125462.5, min: 97712, max: 153213, parClause: { moyenne: 31365.625, min: 24428.0, max: 38303.25 } },
      { n: 18, k: 3, moyenne: 100924.0, min: 78582, max: 123266, parClause: { moyenne: 33641.333333333336, min: 26194.0, max: 41088.666666666664 } },
      { n: 19, k: 3, moyenne: 106180.0, min: 80182, max: 132178, parClause: { moyenne: 35393.333333333336, min: 26727.333333333332, max: 44059.333333333336 } },
      { n: 20, k: 4, moyenne: 147242.5, min: 114661, max: 179824, parClause: { moyenne: 36810.625, min: 28665.25, max: 44956.0 } },
      { n: 21, k: 4, moyenne: 154911.0, min: 116959, max: 192863, parClause: { moyenne: 38727.75, min: 29239.75, max: 48215.75 } },
      { n: 22, k: 4, moyenne: 161097.0, min: 125465, max: 196729, parClause: { moyenne: 40274.25, min: 31366.25, max: 49182.25 } },
      { n: 23, k: 5, moyenne: 215982.5, min: 168170, max: 263795, parClause: { moyenne: 43196.5, min: 33634.0, max: 52759.0 } },
      { n: 24, k: 4, moyenne: 181784.0, min: 137274, max: 226294, parClause: { moyenne: 45446.0, min: 34318.5, max: 56573.5 } },
    ],
    pentes: [
      { repetition: 1, pente: 0.049547869451749924, ic95: [0.04662667053554394, 0.05246906836795591] },
      { repetition: 2, pente: 0.050065767973493186, ic95: [0.04720176799854173, 0.052929767948444645] },
    ],
  },
  A_Qminus: {
    totaux: [1598934, 2611112],
    periodes: [
      { n: 13, k: 3, moyenne: 109577.5, min: 84280, max: 134875, parClause: { moyenne: 36525.833333333336, min: 28093.333333333332, max: 44958.333333333336 } },
      { n: 14, k: 6, moyenne: 226054.5, min: 168585, max: 283524, parClause: { moyenne: 37675.75, min: 28097.5, max: 47254.0 } },
      { n: 15, k: 6, moyenne: 230397.5, min: 177229, max: 283566, parClause: { moyenne: 38399.583333333336, min: 29538.166666666668, max: 47261.0 } },
      { n: 16, k: 3, moyenne: 118826.5, min: 88601, max: 149052, parClause: { moyenne: 39608.833333333336, min: 29533.666666666668, max: 49684.0 } },
      { n: 17, k: 4, moyenne: 161461.5, min: 124217, max: 198706, parClause: { moyenne: 40365.375, min: 31054.25, max: 49676.5 } },
      { n: 18, k: 3, moyenne: 127311.0, min: 97920, max: 156702, parClause: { moyenne: 42437.0, min: 32640.0, max: 52234.0 } },
      { n: 19, k: 3, moyenne: 131319.0, min: 97934, max: 164704, parClause: { moyenne: 43773.0, min: 32644.666666666668, max: 54901.333333333336 } },
      { n: 20, k: 4, moyenne: 178456.0, min: 137274, max: 219638, parClause: { moyenne: 44614.0, min: 34318.5, max: 54909.5 } },
      { n: 21, k: 4, moyenne: 184076.0, min: 137253, max: 230899, parClause: { moyenne: 46019.0, min: 34313.25, max: 57724.75 } },
      { n: 22, k: 4, moyenne: 187591.5, min: 144319, max: 230864, parClause: { moyenne: 46897.875, min: 36079.75, max: 57716.0 } },
      { n: 23, k: 5, moyenne: 246524.0, min: 189611, max: 303437, parClause: { moyenne: 49304.8, min: 37922.2, max: 60687.4 } },
      { n: 24, k: 4, moyenne: 203428.0, min: 151711, max: 255145, parClause: { moyenne: 50857.0, min: 37927.75, max: 63786.25 } },
    ],
    pentes: [
      { repetition: 1, pente: 0.02954788807558161, ic95: [0.026626548523855553, 0.032469227627307674] },
      { repetition: 2, pente: 0.030065843886169553, ic95: [0.027201924080747418, 0.03292976369159169] },
    ],
  },
  B_Qplus: {
    totaux: [1997086, 3394722],
    periodes: [
      { n: 13, k: 3, moyenne: 110105.5, min: 82611, max: 137600, parClause: { moyenne: 36701.833333333336, min: 27537.0, max: 45866.666666666664 } },
      { n: 14, k: 6, moyenne: 236524.0, min: 171991, max: 301057, parClause: { moyenne: 39420.666666666664, min: 28665.166666666668, max: 50176.166666666664 } },
      { n: 15, k: 6, moyenne: 250788.5, min: 188188, max: 313389, parClause: { moyenne: 41798.083333333336, min: 31364.666666666668, max: 52231.5 } },
      { n: 16, k: 3, moyenne: 134685.0, min: 97919, max: 171451, parClause: { moyenne: 44895.0, min: 32639.666666666668, max: 57150.333333333336 } },
      { n: 17, k: 4, moyenne: 190389.0, min: 142883, max: 237895, parClause: { moyenne: 47597.25, min: 35720.75, max: 59473.75 } },
      { n: 18, k: 3, moyenne: 156247.0, min: 117231, max: 195263, parClause: { moyenne: 52082.333333333336, min: 39077.0, max: 65087.666666666664 } },
      { n: 19, k: 3, moyenne: 167821.5, min: 122033, max: 213610, parClause: { moyenne: 55940.5, min: 40677.666666666664, max: 71203.33333333333 } },
      { n: 20, k: 4, moyenne: 237257.0, min: 178034, max: 296480, parClause: { moyenne: 59314.25, min: 44508.5, max: 74120.0 } },
      { n: 21, k: 4, moyenne: 254836.5, min: 185272, max: 324401, parClause: { moyenne: 63709.125, min: 46318.0, max: 81100.25 } },
      { n: 22, k: 4, moyenne: 270174.5, min: 202761, max: 337588, parClause: { moyenne: 67543.625, min: 50690.25, max: 84397.0 } },
      { n: 23, k: 5, moyenne: 369542.0, min: 277265, max: 461819, parClause: { moyenne: 73908.4, min: 55453.0, max: 92363.8 } },
      { n: 24, k: 4, moyenne: 317533.5, min: 230898, max: 404169, parClause: { moyenne: 79383.375, min: 57724.5, max: 101042.25 } },
    ],
    pentes: [
      { repetition: 1, pente: 0.06954791606178946, ic95: [0.06662668885529183, 0.0724691432682871] },
      { repetition: 2, pente: 0.07006551901906839, ic95: [0.06720145025898171, 0.07292958777915508] },
    ],
  },
};

/* A2 — EXPERIENCE 1, lue dans docs/pilot/experience-reel-2026-11-03-f-platform.json :
 * pour chaque repetition r = 1..10, ln( Σ_{n=13..24} tokens.total(B, r, n)
 * / Σ_{n=13..24} tokens.total(A, r, n) ) — `tokens.total` y est la somme de
 * toutes les categories. Moyenne 0,7652927984442246 ; sd (n−1) 0,16780568373923138
 * (le pre-enregistrement : 0,765 et 0,168). Recalcule par la suite depuis le
 * fichier (PRECONDITION). */
const EXPERIENCE_1 = {
  valeurs: [
    0.5942892461810841, // rep 1 : ln(7865944 / 4341645)
    1.0767421927776386, // rep 2 : ln(12373163 / 4215582)
    0.8824593591013853, // rep 3 : ln(11487711 / 4753202)
    0.7589682921194615, // rep 4 : ln(8289486 / 3880716)
    0.887915531301428, // rep 5 : ln(9817640 / 4040083)
    0.7841029733604524, // rep 6 : ln(9446041 / 4312392)
    0.7240117194984395, // rep 7 : ln(8287936 / 4018020)
    0.519638216533338, // rep 8 : ln(7293926 / 4337958)
    0.5891482930006324, // rep 9 : ln(7560218 / 4194406)
    0.8356521605683864, // rep 10 : ln(9054098 / 3925781)
  ],
  mean: 0.7652927984442246,
  sd: 0.16780568373923138,
};

/* A2 — E1 APPARIE, calcul a la main :
 *   E1_1 = ln(1598934 / 1307359) = 0,20132808544886402
 *   E1_2 = ln(2611112 / 2092765) = 0,2212900261045894
 *   moyenne = 0,2113090557767267 ; sd = |E1_1 − E1_2|/√2 = 0,014115223603306849 ;
 *   se = sd/√2 = 0,009980970327862685 ; t = moyenne/se = 21,1711936650929 ; ddl 1 ;
 *   p = 1 − (2/π)·atan(t) (loi de Cauchy, t a 1 ddl) = 0,03004776072934118 ;
 *   t_{0,975;1} = 12,706204736174707 ; ic95 = moyenne ± 12,7062…·se. */
const ATTENDU_E1 = {
  valeurs: [0.20132808544886402, 0.2212900261045894],
  mean: 0.2113090557767267,
  sd: 0.014115223603306849,
  t: 21.1711936650929,
  df: 1,
  p: 0.03004776072934118,
  p_holm: 0.03004776072934118,
  ic95: [0.08448880332521883, 0.3381293082282346] as [number, number],
  reject: true,
};
/* A2 — E2 COMPARE PAR WELCH A L'EXPERIENCE 1, calcul a la main :
 *   E2_1 = ln(1997086 / 1307359) = 0,4236800463496096
 *   E2_2 = ln(3394722 / 2092765) = 0,48373571439792695
 *   m2 = 0,4537078803737683 ; s2 = 0,042465770125653474 ; n2 = 2 ;
 *   m1 = 0,7652927984442246 ; s1 = 0,16780568373923138 ; n1 = 10 ;
 *   v2 = s2²/2 = 0,000901671… ; v1 = s1²/10 = 0,002815874… ;
 *   se = √(v1+v2) = 0,06097167839006497 ; difference = m2 − m1 = −0,3115849180704563 ;
 *   t = difference/se = −5,110322141324348 ;
 *   ddl = (v1+v2)²/(v2²/1 + v1²/9) = 8,158161042758616 ;
 *   p = 2·P(T_ddl > |t|) (fonction beta incomplete regularisee
 *       I_{ddl/(ddl+t²)}(ddl/2, 1/2)) = 0,0008640285664332581 (verifie aussi par
 *       integration numerique de la densite) ;
 *   t_{0,975; 8,158…} = 2,298245555895548 ; difference_ic95 = difference ± 2,2982…·se ;
 *   ic95 (moyenne de E2 seule, 1 ddl) = m2 ± 12,706204736174707·s2/√2.
 * HOLM (2 hypotheses) : p(1) = p_E2 = 0,000864… -> 2·p(1) = 0,0017280571328665163 ;
 *   p(2) = p_E1 = 0,0300… -> max(0,00172…, 0,0300…) = 0,03004776072934118.
 *   Decisions a alpha = 0,05 : H1 rejetee, H2 rejetee (E2 plus petit que dans
 *   l'experience 1). */
const ATTENDU_E2 = {
  valeurs: [0.4236800463496096, 0.48373571439792695],
  mean: 0.4537078803737683,
  sd: 0.042465770125653474,
  difference: -0.3115849180704563,
  t: -5.110322141324348,
  df: 8.158161042758616,
  p: 0.0008640285664332581,
  p_holm: 0.0017280571328665163,
  ic95: [0.07216807347893595, 0.8352476872686007] as [number, number],
  difference_ic95: [-0.45171280696591576, -0.17145702917499686] as [number, number],
  reject: true,
};

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T82.spec.ts. */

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
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);

/** Egalite numerique a tolerance relative (et absolue pres de 0). */
function proche(recu: unknown, attendu: number, tol = 1e-6): boolean {
  return typeof recu === 'number' && Number.isFinite(recu) && Math.abs(recu - attendu) <= tol * Math.max(1, Math.abs(attendu));
}
/** p-valeurs : tolerance relative 1e-5, ou absolue 1e-9. */
function procheP(recu: unknown, attendu: number): boolean {
  return typeof recu === 'number' && Number.isFinite(recu) && Math.abs(recu - attendu) <= Math.max(1e-9, 1e-5 * Math.abs(attendu));
}

/* ════════════════════════════════════ PostgreSQL REEL (ADR-024 L93) */

const RUN = `t85_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t85-${prefixe}-`)));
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

/** Comme execFileSync, mais sans bloquer : le temoin et la campagne XL tournent en parallele. */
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

/* ════════════════════════ faux executable claude (reprise T47/.../T82) */

const CLAUDE_FIXTURE_BIN_DIR = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli', 't85-cellules-derive.mjs');
const AIGUILLAGE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 't85-cellule-candidate.mjs');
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
}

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
  return { archive, sha256, fichiers, listeArchive };
}

/* ══════════════════════════════════════════════════════ journaux du faux */

interface SessionJournal {
  at: number;
  run: string;
  cwd: string;
  bras: 'A' | 'B';
  base: string;
  cellule: string;
  rang: number;
  periode: number;
  prompt: string;
  tokens: number;
  drop_clause: string;
  module_retire: string | null;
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
  for (const r of ['W', 'XL']) {
    const f = path.join(etat, `derive-log-${r}`, 'errors.log');
    if (fs.existsSync(f)) out += fs.readFileSync(f, 'utf8');
  }
  return out;
}

/* ═════════════════════════════════════════════════ lignes persistees */

interface LigneSession {
  trajectory_key: string;
  period_index: number;
  workspace_dir: string;
  usage: unknown;
}
interface LigneNotee {
  trajectory_key: string;
  period_index: number;
  configuration_id: string;
  regressions?: unknown;
  background?: unknown;
}
interface LigneTrajectoire {
  trajectory_key: string;
  configuration_id: string;
}

function lignesSessions(db: string): LigneSession[] {
  return lignes<LigneSession>(
    db,
    `SELECT row_to_json(t) FROM (SELECT campaign_id AS trajectory_key, period_index, workspace_dir, usage
       FROM bench_claude_cli_periods ORDER BY campaign_id, period_index) t`,
  );
}
/** Toutes les colonnes (la colonne `background` de T83 peut manquer a HEAD). */
function lignesNotees(db: string): LigneNotee[] {
  return lignes<LigneNotee>(db, 'SELECT row_to_json(t) FROM bench_f_platform_pilot_periods t ORDER BY t.trajectory_key, t.period_index');
}
function trajectoiresCompilees(db: string, campagne: string): LigneTrajectoire[] {
  return lignes<LigneTrajectoire>(
    db,
    `SELECT row_to_json(t) FROM (SELECT trajectory_key, configuration_id FROM bench_pilot_conduct_trajectories
       WHERE campaign_id = '${campagne.replace(/'/g, "''")}' ORDER BY trajectory_key) t`,
  );
}

const CATEGORIES = ['input_fresh', 'output', 'cache_read', 'cache_write_5m', 'cache_write_1h', 'cache_write_unresolved'];
/** Total des jetons d'une ligne persistee : toutes categories, tous modeles. */
function totalUsage(u: unknown): number | null {
  const entrees = Array.isArray(u) ? u : estObjet(u) ? [u] : [];
  if (entrees.length === 0) return null;
  let t = 0;
  for (const e of entrees) {
    if (!estObjet(e)) continue;
    for (const c of CATEGORIES) if (typeof e[c] === 'number') t += e[c] as number;
  }
  return t;
}
const repetitionDeCle = (t: string): number | null => {
  const m = /--rep(\d+)$/.exec(t);
  return m === null ? null : Number(m[1]);
};
const celluleDeConfiguration = (c: string): Cellule | null => CELLULES.find((x) => CONFIGURATION_DE_LA_CELLULE[x] === c) ?? null;

/* ═══════════════════════════════════════════════════ lecture du rapport (II.4) */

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
function analyseXL(rapport: Json | null): Json | null {
  if (rapport === null) return null;
  if (estObjet(rapport.xl_analysis)) return rapport.xl_analysis;
  for (const o of objets(rapport)) if (estObjet(o.xl_analysis)) return o.xl_analysis;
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

/** Defauts d'une statistique {mean, min, max}. */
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

/* ══════════════════════════════════════════════ le scenario (II), une fois */

interface Scenario {
  preconditions: string[];
  bases: Record<'Qplus' | 'Qminus', BaseFabriquee>;
  temoin: AppelCli;
  xl: AppelCli;
  dbXL: string;
  sessionsTemoin: SessionJournal[];
  sessionsXL: SessionJournal[];
  persisteesXL: LigneSession[];
  noteesXL: LigneNotee[];
  trajectoires: LigneTrajectoire[];
  moduleDeFond: string | null;
}

let SCENARIO: Promise<Scenario> | null = null;

function scenario(): Promise<Scenario> {
  if (SCENARIO === null) SCENARIO = construireScenario();
  return SCENARIO;
}

async function construireScenario(): Promise<Scenario> {
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, AIGUILLAGE, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN, SOURCE_DE_CLAUSES]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const preconditions: string[] = [];
  const etat = repertoireJetable('etat');
  const jeton = randomUUID();
  const seau = (s: string): string => `bench-${RUN}-${s}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);

  /* ── la source de clauses : k_n de P13 a P24 (II.4) ── */
  const code = `import(${JSON.stringify(`file://${SOURCE_DE_CLAUSES}`)}).then((m) => process.stdout.write(JSON.stringify(m.PLATFORM_CLAUSES.map((c) => c.enters))))`;
  const entrees = JSON.parse(execFileSync('node', ['--input-type=module', '-e', code], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 })) as unknown[];
  for (const n of PERIODES) {
    const k = entrees.filter((e) => indexDePeriode(e) === n).length;
    if (k !== CLAUSES_DU_TICKET[n]) preconditions.push(`PRECONDITION clauses du ticket P${nn(n)} : ${k} dans la source, ${String(CLAUSES_DU_TICKET[n])} ecrites ici`);
  }

  /* ── l'experience 1, recalculee depuis le fichier archive (IV) ── */
  try {
    const x = JSON.parse(fs.readFileSync(path.join(REPO, SOURCE_EXPERIENCE_1), 'utf8')) as { periodes: { arm: string; repetition: number; period_index: number; tokens: { total: number } }[] };
    for (let r = 1; r <= 10; r += 1) {
      const somme = (bras: string): number =>
        x.periodes.filter((p) => p.arm === bras && p.repetition === r && p.period_index >= 13 && p.period_index <= 24).reduce((a, p) => a + p.tokens.total, 0);
      const v = Math.log(somme('B') / somme('A'));
      if (!proche(v, EXPERIENCE_1.valeurs[r - 1] as number, 1e-12)) preconditions.push(`PRECONDITION experience 1 rep ${String(r)} : ${String(v)} dans le fichier, ${String(EXPERIENCE_1.valeurs[r - 1])} ecrit ici`);
    }
  } catch (e) {
    preconditions.push(`PRECONDITION fichier de l'experience 1 illisible : ${String(e)}`);
  }

  /* ── coherence interne des valeurs ecrites a la main ── */
  for (const c of CELLULES) {
    for (const r of REPETITIONS) {
      const t = JETONS[c][r].reduce((a, b) => a + b, 0);
      if (t !== ATTENDU_PAR_CELLULE[c].totaux[r - 1]) preconditions.push(`PRECONDITION table ${c} rep ${String(r)} : total ${String(t)}`);
    }
  }

  /* ── les bases (II.1) ── */
  const bases = { Qplus: construireBase('Qplus', jeton, etat), Qminus: construireBase('Qminus', jeton, etat) };
  for (const q of ['Qplus', 'Qminus'] as const) {
    if (rendu(bases[q].listeArchive) !== rendu(bases[q].fichiers)) preconditions.push(`PRECONDITION archive ${q} : ${rendu(bases[q].listeArchive)}`);
  }
  if (bases.Qplus.sha256 === bases.Qminus.sha256) preconditions.push('PRECONDITION les bases Q+ et Q− ne se distinguent pas');

  /* ── les manifestes (II.1, II.2) ── */
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  const brasT76 = (brut.arms ?? []) as { arm: string; method_instruction: string | null }[];
  const consigne = brasT76.find((b) => b.arm === 'B')?.method_instruction ?? '';
  if (consigne === '') preconditions.push('PRECONDITION le manifeste de T76 ne porte pas de consigne du bras B');
  const manifesteTemoin = path.join(etat, 'manifest-t85-temoin-experience-1.json');
  fs.writeFileSync(manifesteTemoin, JSON.stringify({ ...brut, repetitions: 1 }, null, 2));
  const xl: Json = {
    schema: 'bench.pilot.manifest/1',
    corpus: {
      groups: [
        {
          source_parent_project_id: 'PRJ-PILOT-T85-F-PLATFORM-XL',
          source_scenario_id: 'F-PLATFORM',
          clone_instance_ids: ['PRJ-PILOT-T85-F-PLATFORM-XL-clone-1'],
        },
      ],
    },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: CELLULES.map((c) => CONFIGURATION_DE_LA_CELLULE[c]),
    repetitions: REPETITIONS.length,
    periods_per_trajectory: DERNIERE_PERIODE,
    start_period: PERIODE_DE_DEPART,
    background: 'bases/f-platform-xl',
    arms: CELLULES.map((c) => ({
      arm: BRAS_DE_LA_CELLULE[c],
      configuration: CONFIGURATION_DE_LA_CELLULE[c],
      label: c,
      method_instruction: BRAS_TEMOIN_DE_LA_CELLULE[c] === 'B' ? consigne : null,
      base: { archive: bases[BASE_DE_LA_CELLULE[c]].archive, sha256: bases[BASE_DE_LA_CELLULE[c]].sha256 },
    })),
    xl_cells: Object.fromEntries(CELLULES.map((c) => [c, BRAS_DE_LA_CELLULE[c]])),
  };
  const manifesteXL = path.join(etat, 'manifest-t85-xl.json');
  fs.writeFileSync(manifesteXL, JSON.stringify(xl, null, 2));

  const tableDesJetons: Record<string, number> = {};
  for (const c of CELLULES) for (const r of REPETITIONS) PERIODES.forEach((n, i) => (tableDesJetons[`${c}|${String(r)}|${String(n)}`] = JETONS[c][r][i] as number));

  const conduire = (etiquette: 'W' | 'XL', manifeste: string, db: string, camp: string): Promise<AppelCli> => {
    const env = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, `derive-log-${etiquette}`),
      BENCH_FAKE_CLAUDE_T85_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_T85_RUN: etiquette,
      BENCH_FAKE_CLAUDE_T85_INSTRUCTION: consigne,
      BENCH_FAKE_CLAUDE_T85_TOKENS: JSON.stringify(tableDesJetons),
      BENCH_FAKE_CLAUDE_T85_PLAN: JSON.stringify(PLAN),
    });
    return lancer(
      'pilot-conduct',
      [
        manifeste,
        '--campaign-id', camp,
        '--postgres-database', db,
        '--s3-bucket', seau(etiquette),
        '--mode', 'recorded',
        '--provider', 'claude-cli',
        '--live',
        '--candidate-workspace-root', repertoireJetable(`ws-${etiquette}`),
      ],
      env,
    );
  };

  // Construire une fois AVANT de lancer les deux executions en parallele.
  if (!entreesCli().some((c) => c.label === 'apps/cli:bin' && fs.existsSync(c.argv[0] as string))) construireUneFois([]);
  const dbTemoin = creerBase('temoin');
  const dbXL = creerBase('xl');
  const campXL = `t85-xl-${RUN}-${randomUUID()}`;
  const [temoin, xlAppel] = await Promise.all([
    conduire('W', manifesteTemoin, dbTemoin, `t85-temoin-${RUN}-${randomUUID()}`),
    conduire('XL', manifesteXL, dbXL, campXL),
  ]);

  if (temoin.resultat === null || temoin.exit !== 0) preconditions.push(`PRECONDITION ${messageEchec('pilot-conduct temoin (experience 1)', temoin)}`);
  const journaux = lireSessions(etat);
  const sessionsTemoin = journaux.filter((s) => s.run === 'W');
  for (const b of ['A', 'B'] as const) {
    for (let n = 1; n <= DERNIERE_PERIODE; n += 1) {
      const k = sessionsTemoin.filter((s) => s.cellule === `W-${b}` && s.periode === n).length;
      if (k !== 1) preconditions.push(`PRECONDITION temoin bras ${b} P${nn(n)} : ${String(k)} session(s), attendu 1`);
    }
  }
  // Controle negatif : a chaque periode, les prompts A et B du temoin different.
  for (const n of PERIODES) {
    const a = sessionsTemoin.find((s) => s.cellule === 'W-A' && s.periode === n)?.prompt;
    const b = sessionsTemoin.find((s) => s.cellule === 'W-B' && s.periode === n)?.prompt;
    if (a === undefined || b === undefined || a === b || !b.includes(consigne) || a.includes(consigne)) {
      preconditions.push(`PRECONDITION temoin P${nn(n)} : prompts A et B non distincts ou consigne mal placee`);
    }
  }
  const erreurs = erreursDeDerivation(etat);
  if (erreurs !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);

  const moduleDeFond = ((): string | null => {
    try {
      const c = JSON.parse(fs.readFileSync(path.join(REPO, 'bases', 'f-platform-xl', 'catalogue.json'), 'utf8')) as { modules?: { id?: unknown }[] };
      const id = c.modules?.[0]?.id;
      return typeof id === 'string' ? id : null;
    } catch {
      return null;
    }
  })();

  return {
    preconditions,
    bases,
    temoin,
    xl: xlAppel,
    dbXL,
    sessionsTemoin,
    sessionsXL: journaux.filter((s) => s.run === 'XL'),
    persisteesXL: lignesSessions(dbXL),
    noteesXL: lignesNotees(dbXL),
    trajectoires: trajectoiresCompilees(dbXL, campXL),
    moduleDeFond,
  };
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'bases-temoin-et-donnees-de-reference-prets');
}

/** Trajectoires XL de chaque cellule, avec leur repetition ; et les defauts de la campagne. */
function trajectoiresParCellule(s: Scenario): { parCellule: Record<Cellule, { cle: string; repetition: number; espace: string | null }[]>; defauts: string[] } {
  const defauts: string[] = [];
  if (s.xl.exit !== 0 || s.xl.resultat === null) defauts.push(`campagne XL : ${messageEchec('pilot-conduct XL', s.xl)}`);
  const parCellule = { A_Qplus: [], A_Qminus: [], B_Qplus: [] } as Record<Cellule, { cle: string; repetition: number; espace: string | null }[]>;
  for (const t of s.trajectoires) {
    const c = celluleDeConfiguration(t.configuration_id);
    const r = repetitionDeCle(t.trajectory_key);
    if (c === null || r === null) {
      defauts.push(`trajectoire ${t.trajectory_key} : configuration ${t.configuration_id} ou repetition inconnue`);
      continue;
    }
    const l = s.persisteesXL.find((x) => x.trajectory_key === t.trajectory_key);
    parCellule[c].push({ cle: t.trajectory_key, repetition: r, espace: l === undefined ? null : reel(l.workspace_dir) });
  }
  for (const c of CELLULES) {
    parCellule[c].sort((a, b) => a.repetition - b.repetition);
    if (rendu(parCellule[c].map((x) => x.repetition)) !== rendu([...REPETITIONS])) {
      defauts.push(`cellule ${c} : trajectoires compilees de repetitions ${rendu(parCellule[c].map((x) => x.repetition))}, attendu [1,2]`);
    }
  }
  return { parCellule, defauts };
}

/** PRECONDITIONS de donnees (II.3) : rang = repetition, jetons persistes = table, sessions P13..P24. */
function defautsDeDonnees(s: Scenario, parCellule: Record<Cellule, { cle: string; repetition: number; espace: string | null }[]>): string[] {
  const d: string[] = [];
  for (const c of CELLULES) {
    for (const t of parCellule[c]) {
      const ses = s.sessionsXL.filter((x) => t.espace !== null && reel(x.cwd) === t.espace);
      const rangs = [...new Set(ses.map((x) => x.rang))];
      const cellules = [...new Set(ses.map((x) => x.cellule))];
      if (rendu(rangs) !== rendu([t.repetition]) || rendu(cellules) !== rendu([c])) {
        d.push(`PRECONDITION ${c} rep ${String(t.repetition)} : le faux claude y a vu cellule(s) ${rendu(cellules)} et rang(s) ${rendu(rangs)}`);
      }
      for (const [i, n] of PERIODES.entries()) {
        const l = s.persisteesXL.filter((x) => x.trajectory_key === t.cle && x.period_index === n);
        const total = l.length === 1 ? totalUsage(l[0]?.usage) : null;
        if (total !== JETONS[c][t.repetition as 1 | 2][i]) {
          d.push(`PRECONDITION ${c} rep ${String(t.repetition)} P${nn(n)} : ${String(l.length)} session(s) persistee(s), total de jetons ${rendu(total)}, attendu ${String(JETONS[c][t.repetition as 1 | 2][i])}`);
        }
      }
    }
  }
  return d;
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T85 — rapport de l experience F-PLATFORM-XL', () => {
  test(
    'T85.A1 — trois cellules, deux repetitions, P13 a P24 : chaque prompt de A·Q+ et A·Q− est celui du bras A de F-PLATFORM a la meme periode, et chaque prompt de B·Q+ celui du bras B',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const { parCellule, defauts } = trajectoiresParCellule(s);
      // 1. Les prompts, octet pour octet.
      for (const c of CELLULES) {
        const brasTemoin = BRAS_TEMOIN_DE_LA_CELLULE[c];
        for (const t of parCellule[c]) {
          const ses = s.sessionsXL.filter((x) => t.espace !== null && reel(x.cwd) === t.espace);
          const avant = ses.filter((x) => x.periode < PERIODE_DE_DEPART);
          if (avant.length > 0) defauts.push(`${c} rep ${String(t.repetition)} : ${String(avant.length)} session(s) avant P13`);
          for (const n of PERIODES) {
            const ici = ses.filter((x) => x.periode === n);
            const ref = s.sessionsTemoin.find((x) => x.cellule === `W-${brasTemoin}` && x.periode === n);
            if (ici.length !== 1 || ici[0] === undefined || ref === undefined) {
              defauts.push(`${c} rep ${String(t.repetition)} P${nn(n)} : ${String(ici.length)} session(s), attendu 1`);
              continue;
            }
            const a = Buffer.from(ici[0].prompt, 'utf8');
            const b = Buffer.from(ref.prompt, 'utf8');
            if (!a.equals(b)) {
              let i = 0;
              while (i < a.length && i < b.length && a[i] === b[i]) i += 1;
              defauts.push(
                `${c} rep ${String(t.repetition)} P${nn(n)} : prompt different de celui du bras ${brasTemoin} de F-PLATFORM (${String(a.length)} contre ${String(b.length)} octets, premier ecart a l'octet ${String(i)} : ${rendu(ici[0].prompt.slice(Math.max(0, i - 20), i + 40))} / ${rendu(ref.prompt.slice(Math.max(0, i - 20), i + 40))})`,
              );
            }
          }
        }
      }
      // 2. Le rapport identifie chaque cellule par son bras et ses trajectoires.
      const xl = analyseXL(s.xl.resultat);
      if (xl === null) defauts.push(`rapport : aucune analyse xl_analysis (cles de premier niveau ${rendu(Object.keys(s.xl.resultat ?? {}))})`);
      else {
        const cells = estObjet(xl.cells) ? xl.cells : {};
        for (const c of CELLULES) {
          const cell = cells[c];
          if (!estObjet(cell)) {
            defauts.push(`rapport : xl_analysis.cells.${c} absente`);
            continue;
          }
          if (cell.arm !== BRAS_DE_LA_CELLULE[c]) defauts.push(`rapport : xl_analysis.cells.${c}.arm = ${rendu(cell.arm)}, attendu ${BRAS_DE_LA_CELLULE[c]}`);
          const vues = liste(cell.trajectories)
            .map((e) => `${rendu(e.repetition)}#${rendu(e.trajectory_key)}`)
            .sort();
          const attendues = parCellule[c].map((t) => `${String(t.repetition)}#${rendu(t.cle)}`).sort();
          if (rendu(vues) !== rendu(attendues)) defauts.push(`rapport : xl_analysis.cells.${c}.trajectories = ${court(rendu(vues), 400)}, attendu ${court(rendu(attendues), 400)}`);
        }
      }
      aucunDefaut(defauts, 'prompts-des-cellules-identiques-a-ceux-des-bras-de-F-PLATFORM');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T85.A2 — sur des donnees fabriquees, le rapport retrouve E1 apparie, E2 par Welch contre l experience 1, leurs IC a 95 %, leurs p bruts et ajustes par Holm, et les decisions',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const { parCellule, defauts } = trajectoiresParCellule(s);
      defauts.push(...defautsDeDonnees(s, parCellule));
      // Controle de discrimination (IV) : Bonferroni ne rejetterait pas H1, Holm la rejette.
      exige(
        Math.min(1, 2 * ATTENDU_E1.p) >= ALPHA && ATTENDU_E1.p_holm < ALPHA,
        'holm-et-bonferroni-se-distinguent-sur-ces-donnees',
        `DONNEES-NON-DISCRIMINANTES : p(E1) = ${String(ATTENDU_E1.p)}`,
      );
      const xl = analyseXL(s.xl.resultat);
      if (xl === null) defauts.push(`rapport : aucune analyse xl_analysis (cles de premier niveau ${rendu(Object.keys(s.xl.resultat ?? {}))})`);
      else {
        if (!proche(xl.alpha, ALPHA, 1e-12)) defauts.push(`xl_analysis.alpha = ${rendu(xl.alpha)}, attendu 0.05`);
        // 1. Le cout de chaque trajectoire (P13..P24) par cellule.
        const cells = estObjet(xl.cells) ? xl.cells : {};
        for (const c of CELLULES) {
          const cell = cells[c];
          for (const r of REPETITIONS) {
            const e = estObjet(cell) ? parRepetition(cell.costs, r) : undefined;
            if (!proche(e?.tokens, ATTENDU_PAR_CELLULE[c].totaux[r - 1] as number, 1e-12)) {
              defauts.push(`xl_analysis.cells.${c}.costs rep ${String(r)} = ${rendu(e?.tokens)}, attendu ${String(ATTENDU_PAR_CELLULE[c].totaux[r - 1])}`);
            }
          }
        }
        // 2. E1 et E2.
        const verifierEffet = (nom: 'E1' | 'E2', attendu: typeof ATTENDU_E1 | typeof ATTENDU_E2): void => {
          const e = xl[nom];
          if (!estObjet(e)) {
            defauts.push(`xl_analysis.${nom} absent`);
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
        verifierEffet('E1', ATTENDU_E1);
        verifierEffet('E2', ATTENDU_E2);
        const e2 = xl.E2;
        if (estObjet(e2)) {
          if (!proche(e2.difference, ATTENDU_E2.difference, 1e-6)) defauts.push(`E2.difference = ${rendu(e2.difference)}, attendu ${String(ATTENDU_E2.difference)}`);
          defauts.push(...defautsIntervalle('E2.difference_ci95', e2.difference_ci95, ATTENDU_E2.difference_ic95));
        }
        // 3. Les 10 valeurs de l'experience 1, lues dans le fichier archive.
        const x1 = xl.experience1;
        if (!estObjet(x1)) defauts.push('xl_analysis.experience1 absent');
        else {
          const vals = Array.isArray(x1.values) ? x1.values : [];
          if (vals.length !== 10 || EXPERIENCE_1.valeurs.some((v, i) => !proche(vals[i], v, 1e-9))) {
            defauts.push(`experience1.values = ${court(rendu(vals), 400)}, attendu (repetitions 1 a 10) ${rendu(EXPERIENCE_1.valeurs)}`);
          }
          if (!proche(x1.mean, EXPERIENCE_1.mean, 1e-9)) defauts.push(`experience1.mean = ${rendu(x1.mean)}, attendu ${String(EXPERIENCE_1.mean)}`);
          if (!proche(x1.sd, EXPERIENCE_1.sd, 1e-9)) defauts.push(`experience1.sd = ${rendu(x1.sd)}, attendu ${String(EXPERIENCE_1.sd)}`);
          if (typeof x1.source !== 'string' || !x1.source.endsWith('experience-reel-2026-11-03-f-platform.json')) {
            defauts.push(`experience1.source = ${rendu(x1.source)}, attendu ${SOURCE_EXPERIENCE_1}`);
          }
        }
      }
      aucunDefaut(defauts, 'E1-apparie-E2-welch-holm-et-decisions-retrouves');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T85.A3 — par cellule et par periode : cout moyen, minimum et maximum, cout par clause du ticket, note de fond et regressions ; par repetition : pente de ln(jetons par clause) et son IC a 95 %',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const { parCellule, defauts } = trajectoiresParCellule(s);
      const xl = analyseXL(s.xl.resultat);
      if (xl === null) defauts.unshift(`rapport : aucune analyse xl_analysis (cles de premier niveau ${rendu(Object.keys(s.xl.resultat ?? {}))})`);
      defauts.push(...defautsDeDonnees(s, parCellule));
      const sansNote: string[] = [];
      // Regressions et notes de fond persistees (lignes notees, T76/T83), et attendues a la main.
      const noteDe = (cle: string, n: number): number | null => {
        const l = s.noteesXL.find((x) => x.trajectory_key === cle && x.period_index === n);
        const b = l?.background;
        return estObjet(b) && typeof b.score === 'number' ? b.score : null;
      };
      const regressionsDe = (cle: string, n: number): string[] | null => {
        const l = s.noteesXL.find((x) => x.trajectory_key === cle && x.period_index === n);
        return l === undefined || !Array.isArray(l.regressions) ? null : (l.regressions as unknown[]).map(String).sort();
      };
      // La clause privee n'est une regression QUE dans la trajectoire privee, de P16 a P24 (PRECONDITION :
      // les regressions ne sont pas un champ vide). Les autres regressions persistees viennent de la
      // notation reelle de T74 (le retrait d'une clause en entraine d'autres) : elles font foi telles quelles.
      const privee = (c: Cellule, r: number, n: number): boolean =>
        c === PLAN.privation.cellule && r === PLAN.privation.rang && n >= PLAN.privation.depuis;
      for (const c of CELLULES) {
        for (const t of parCellule[c]) {
          for (const n of PERIODES) {
            const reg = regressionsDe(t.cle, n);
            if (reg === null || reg.includes(CLAUSE_PRIVEE) !== privee(c, t.repetition, n)) {
              defauts.push(`PRECONDITION ${c} rep ${String(t.repetition)} P${nn(n)} : regressions persistees ${court(rendu(reg), 200)}, ${privee(c, t.repetition, n) ? 'qui doivent' : 'qui ne doivent pas'} contenir ${CLAUSE_PRIVEE}`);
            }
            const note = noteDe(t.cle, n);
            const retire = s.moduleDeFond !== null && c === PLAN.retrait.cellule && t.repetition === PLAN.retrait.rang && n >= PLAN.retrait.depuis;
            if (note === null) sansNote.push(`${c}/${String(t.repetition)}/P${nn(n)}`);
            else if (retire ? !(note < 1) : note !== 1) {
              defauts.push(`PRECONDITION ${c} rep ${String(t.repetition)} P${nn(n)} : note de fond persistee ${String(note)}, attendu ${retire ? '< 1 (module retire)' : '1 (fidele)'}`);
            }
          }
        }
      }
      if (sansNote.length > 0) defauts.push(`${String(sansNote.length)} session(s) sans note de fond persistee (colonne background de T83) : ${rendu(sansNote.slice(0, 6))}`);
      if (xl !== null) {
        const cells = estObjet(xl.cells) ? xl.cells : {};
        for (const c of CELLULES) {
          const cell = cells[c];
          if (!estObjet(cell)) {
            defauts.push(`xl_analysis.cells.${c} absente`);
            continue;
          }
          const att = ATTENDU_PAR_CELLULE[c];
          const periodes = liste(cell.periods);
          const vues = periodes.map((p) => indexDePeriode(p.period));
          if (rendu(vues) !== rendu(PERIODES)) defauts.push(`${c}.periods : periodes ${rendu(vues)}, attendu 13 a 24 dans l'ordre`);
          for (const [i, n] of PERIODES.entries()) {
            const a = att.periodes[i] as AttenduPeriode;
            const p = periodes.find((x) => indexDePeriode(x.period) === n);
            const et = `${c} P${nn(n)}`;
            if (p === undefined) {
              defauts.push(`${et} : periode absente du rapport`);
              continue;
            }
            if (p.ticket_clauses !== a.k) defauts.push(`${et}.ticket_clauses = ${rendu(p.ticket_clauses)}, attendu ${String(a.k)}`);
            defauts.push(...defautsStat(`${et}.cost`, p.cost, { mean: a.moyenne, min: a.min, max: a.max }));
            defauts.push(...defautsStat(`${et}.cost_per_clause`, p.cost_per_clause, { mean: a.parClause.moyenne, min: a.parClause.min, max: a.parClause.max }));
            const notes: number[] = [];
            const nbRegressions: number[] = [];
            for (const t of parCellule[c]) {
              const r = t.repetition;
              const e = parRepetition(p.repetitions, r);
              if (e === undefined) {
                defauts.push(`${et}.repetitions : repetition ${String(r)} absente`);
                continue;
              }
              const j = JETONS[c][r as 1 | 2][i] as number;
              if (!proche(e.tokens, j, 1e-12)) defauts.push(`${et} rep ${String(r)}.tokens = ${rendu(e.tokens)}, attendu ${String(j)}`);
              const regA = regressionsDe(t.cle, n) ?? [];
              const regR = Array.isArray(e.regressions) ? (e.regressions as unknown[]).map((x) => (estObjet(x) ? String(x.clause) : String(x))).sort() : null;
              if (rendu(regR) !== rendu(regA)) defauts.push(`${et} rep ${String(r)}.regressions = ${court(rendu(e.regressions), 200)}, attendu (ligne notee) ${court(rendu(regA), 200)}`);
              nbRegressions.push(regA.length);
              const note = noteDe(t.cle, n);
              if (note !== null) {
                notes.push(note);
                if (!proche(e.background_score, note, 1e-12)) defauts.push(`${et} rep ${String(r)}.background_score = ${rendu(e.background_score)}, note persistee ${String(note)}`);
              }
            }
            defauts.push(...defautsStat(`${et}.regressions`, p.regressions, stat(nbRegressions)));
            if (notes.length === REPETITIONS.length) defauts.push(...defautsStat(`${et}.background_score`, p.background_score, stat(notes)));
          }
          for (const a of att.pentes) {
            const e = parRepetition(cell.slopes, a.repetition);
            const et = `${c}.slopes rep ${String(a.repetition)}`;
            if (e === undefined) {
              defauts.push(`${et} absente`);
              continue;
            }
            if (!proche(e.slope, a.pente, 1e-6)) defauts.push(`${et}.slope = ${rendu(e.slope)}, attendu ${String(a.pente)}`);
            defauts.push(...defautsIntervalle(`${et}.ci95`, e.ci95, a.ic95));
          }
        }
      }
      aucunDefaut(defauts, 'cout-par-feature-note-de-fond-regressions-et-pentes-par-cellule');
    },
    CASE_TIMEOUT_MS,
  );
});
