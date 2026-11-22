/**
 * acceptance/T95.spec.ts — suite d'acceptation de la tache T95.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T95.A1 behaviour — sur des donnees fabriquees dont les effets sont connus,
 *                      H1 et H2, leurs IC a 95 %, les p bruts et ajustes par
 *                      Holm et les decisions sont ceux calcules a la main
 *   T95.A2 behaviour — la ventilation par bras, par periode et par categorie,
 *                      en cout direct et en cout de persistance, est celle
 *                      calculee a la main, et sa somme est egale au cout total
 *                      de chaque bras
 *   T95.A3 behaviour — le rapport donne, par bras et par periode, le cout de
 *                      livraison verte, la part des corrections, les tours, les
 *                      clauses rouges dont les regressions, la note de
 *                      controle, les appels interceptes par le hook et les
 *                      commandes chainees perdues, et l'usage des sous-agents
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T95 est une tache d'extension ; son `spec_source` epingle ADR-027 L236-242
 * (carte T95, qui fait foi pour A1 a A3). Le contrat derive :
 *   - d'ADR-027 decision 3 : grand livre des jetons par session, ventilation en
 *     onze categories (Read, Grep, Glob, Edit, Write, Bash:tests, Bash:serveur,
 *     Bash:autre, Task:Explore, Task:autre, texte), cout DIRECT (sortie de
 *     l'appel emetteur + cache ecrit a l'appel suivant) et cout de PERSISTANCE
 *     (cache lu impute au prorata), somme egale a `modelUsage` ;
 *   - d'ADR-027 decision 4 : le hook compte les appels interceptes et les
 *     commandes chainees perdues ;
 *   - d'ADR-027 decision 6 : trois bras T (temoin), M (methode), H (methode +
 *     hook) ; H1 = ln(cout M / cout T), H2 = ln(cout H / cout M), Holm sur les
 *     deux ; criteres secondaires (ventilation par categorie, type de cout, bras
 *     et etape et son evolution ; part de `Bash:tests` dans M contre celle du
 *     hook dans H ; corrections, regressions, note de controle ; usage
 *     d'Explore) ;
 *   - des suites PROUVEES dont elle reprend le contrat SANS LE CHANGER :
 *       . acceptance/T86.spec.ts : table `bench_qa_gate_turns` (trajectory_key,
 *         period_index, turn, red_clauses, tokens, qa_seed, session_id, ...) ;
 *       . acceptance/T87.spec.ts : ligne notee de `bench_f_platform_pilot_periods`
 *         (arm, repetition, seed, commit_sha, targeted, regressions) et les
 *         definitions de `qa_analysis` (cout de livraison verte, part des
 *         corrections, tours, rouges au tour 0 dont regressions, note de
 *         controle) ; t apparie bilateral, IC a 95 %, Holm (T85, T87, T88) ;
 *       . acceptance/T90.spec.ts II.2-II.4 : `bench_token_ledger_sessions`,
 *         `bench_token_ledger`, `bench_token_ledger_tools` (category),
 *         `bench_token_ledger_costs` (input_tokens, direct_output_tokens,
 *         direct_cache_creation_tokens, persistence_cache_read_tokens ; absente
 *         = zeros) ;
 *       . acceptance/T91.spec.ts II.6 : `bench_test_hook_calls` (session_id,
 *         tool_use_id, chained_lost, outcome, ...) ;
 *       . acceptance/T94.spec.ts II.1-II.2 : `net: true`, trois bras d'une
 *         campagne F-PLATFORM-NET sous porte de QA, note de controle T87 ;
 *       . pilot-conduct (T46) : `bench_pilot_conduct_trajectories` (campaign_id,
 *         trajectory_key, ...) est la SEULE table qui rattache une trajectoire
 *         a sa campagne ;
 *       . T38 (campaign.ts) : archivage d'un rapport dans le stockage objet
 *         REEL par `putArtifact` sous le prefixe `<tache>/<seau>/<campagne>`.
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T95 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, les schemas des tables (T86,
 * T76, T90, T91, pilot-conduct) et le rapport `qa_analysis` de T87 pour suivre
 * ses definitions ; aucune valeur attendue n'en est tiree. Les valeurs
 * attendues sont calculees A LA MAIN (detail en IV et a cote de chaque bloc).
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI (l'implementeur le suit a la lettre ; ADR-027 ne fixe pas
 * de noms)
 *
 * 1. LA COMMANDE. Le rapport d'une campagne F-PLATFORM-NET deja conduite (T94)
 *    est produit APRES COUP, sans session, sans service et sans broker, par
 *
 *      bench net-analysis --campaign-id <id> --postgres-database <db>
 *                         --s3-bucket <seau>
 *
 *    Entrees : la campagne EN BASE (II.2), seule source des mesures ; aucune
 *    autre lecture. Sortie 0 et, sur stdout, UN objet JSON :
 *      { schema: 'bench.net_analysis.result/1', campaign_id: '<id>',
 *        net_analysis: { ... II.3 ... },
 *        artifacts: { json: '<ref>', text: '<ref>' } }
 *    ARTEFACTS (stockage objet REEL, comme l'audit de T38) : la commande ouvre
 *    openS3ArtifactStore({ ...s3TestServiceConfig(), prefix:
 *    `t95/<seau>/<id>` }) de @bench/storage et y depose par putArtifact :
 *      - `json` : les octets UTF-8 d'un JSON dont la valeur est EXACTEMENT
 *        `net_analysis` de stdout ;
 *      - `text` : le rapport en texte (UTF-8), libre sauf ces lignes, chacune
 *        presente telle quelle (une ligne = un '\n' de fin) :
 *          `H1 ln(M/T) : rejetee` ou `H1 ln(M/T) : non rejetee`
 *          `H2 ln(H/M) : rejetee` ou `H2 ln(H/M) : non rejetee`
 *          `bras <X> : cout total <entier>` pour X = T, M, H (cout total II.4).
 *    `artifacts.json` et `artifacts.text` sont les `ref` rendues par putArtifact.
 *
 * 2. LA CAMPAGNE EN BASE (tables reelles, ecrites par T46/T76/T86/T87/T90/T91) :
 *    - trajectoires de la campagne : `bench_pilot_conduct_trajectories` ou
 *      campaign_id = <id> ; RIEN d'une autre campagne de la meme base ;
 *    - bras et repetition d'une trajectoire : colonnes `arm` ('T', 'M', 'H') et
 *      `repetition` de ses lignes notees (`bench_f_platform_pilot_periods`) ;
 *    - periodes de la campagne : les `period_index` distincts de ces lignes
 *      notees, croissants (ici 1, 2, 3) ;
 *    - tours d'une periode : `bench_qa_gate_turns` de (trajectoire, periode),
 *      par `turn` croissant ; chaque tour porte le `session_id` de sa session ;
 *    - ventilation, outils, hook : `bench_token_ledger_costs`,
 *      `bench_token_ledger_tools` et `bench_test_hook_calls` de ces sessions
 *      (TOUS les tours : livraison et corrections) ;
 *    - genres de `Bash:autre` et cibles (T90 II.9) :
 *      `bench_token_ledger_bash_autre` (session_id, genre, input_tokens,
 *      direct_output_tokens, direct_cache_creation_tokens,
 *      persistence_cache_read_tokens) et `bench_token_ledger_targets`
 *      (session_id, scope, target, memes comptes) de ces sessions.
 *
 * 3. LE RAPPORT `net_analysis` (d'autres champs peuvent s'ajouter, a tout
 *    niveau ; une periode est un nombre ; `stat` = { mean, min, max } sur les
 *    repetitions du bras) :
 *      { alpha: 0.05,
 *        periods: [1, 2, 3],
 *        categories: [les onze categories, dans l'ordre de I],
 *        costs: { T|M|H: [ { repetition, trajectory_key, tokens }, ... ] },
 *        H1: { values: [ { repetition, value }, ... ], n, mean, sd,
 *              ci95: [lo, hi], t, df, p, p_holm, reject },
 *        H2: { ...meme forme },
 *        by_arm: { T|M|H: {
 *          total_cost,                    // Σ repetitions Σ periodes cout de livraison verte
 *          breakdown,                     // ventilation de tout le bras (II.5)
 *          bash_autre_breakdown,          // Bash:autre par genre (II.6)
 *          target_breakdown,              // par portee et par cible (II.6)
 *          periods: [ {                   // une par periode, croissantes
 *            period, cost: stat, correction_share: stat, turns: stat,
 *            red_at_turn0: stat, regressions_at_turn0: stat,
 *            control_satisfied: stat, control_regressions: stat,
 *            hook_intercepted: stat, hook_chained_lost: stat,
 *            subagent_explore: stat, subagent_other: stat,
 *            breakdown,                   // Σ sur les repetitions et tous les tours
 *            bash_autre_breakdown, target_breakdown,   // idem (II.6)
 *            repetitions: [ { repetition, trajectory_key, tokens,
 *                             delivery_tokens, correction_tokens,
 *                             correction_share, turns,
 *                             red_at_turn0: [ids tries],
 *                             regressions_at_turn0: [ids tries],
 *                             control: { seed, commit_sha, satisfied, total,
 *                                        regressions: [ids] },
 *                             hook: { intercepted, chained_lost },
 *                             subagents: { explore, other } }, ... ] }, ... ] } },
 *        test_share: { M: { tokens, total, share }, H: { tokens, total, share },
 *                      difference,                // H.share − M.share
 *                      periods: [ { period, M: {...}, H: {...} }, ... ] } }
 *
 * 4. DEFINITIONS.
 *    - cout d'une session : input + output + cache lu + cache ecrit
 *      (`tokens.total` du tour, = Σ de ses lignes `bench_token_ledger_costs`) ;
 *      cout de livraison verte d'une periode : Σ des tours ; livraison : tour 0 ;
 *      corrections : tours >= 1 ; part des corrections : corrections / cout ;
 *      tours : nombre de tours ; cout d'une trajectoire (costs.tokens) : Σ sur
 *      les periodes de la campagne ; cout total d'un bras : Σ de ses
 *      trajectoires ;
 *    - rouges au tour 0 : `red_clauses` du tour 1 ([] sans tour 1), triees ;
 *      dont regressions : celles dont l'entree en vigueur (`enters` de la
 *      source de clauses) precede la periode (T87) ;
 *    - note de controle : la ligne notee ; satisfied = clauses de `targeted` de
 *      score 1 ; total = clauses de `targeted` ; regressions = `regressions` ;
 *      control_regressions = leur NOMBRE ;
 *    - hook : intercepted = lignes de `bench_test_hook_calls` des sessions de
 *      la periode ; chained_lost = Σ des longueurs de `chained_lost` ;
 *    - sous-agents : explore / other = lignes de `bench_token_ledger_tools` de
 *      categorie `Task:Explore` / `Task:autre` des sessions de la periode ;
 *    - H1_r = ln(M_r / T_r), H2_r = ln(H_r / M_r), X_r = cout de la trajectoire
 *      du bras X a la repetition r (MEME r : apparie ; une repetition entre si
 *      les deux bras ont toutes les periodes) ; t apparie bilateral : m, s
 *      (ecart-type d'echantillon), t = m/(s/√n), ddl = n − 1, p bilateral,
 *      ci95 = m ± t_{0,975; n−1}·s/√n ;
 *    - Holm sur DEUX hypotheses (H1, H2) : p(1) <= p(2) ; ajuste(1) = min(1,
 *      2·p(1)) ; ajuste(2) = min(1, max(ajuste(1), p(2))) ; reject = p_holm <
 *      alpha.
 *
 * 5. LA VENTILATION `breakdown` = { total, categories: { <cat>: { input,
 *    direct_output, direct_cache_creation, direct, persistence, total, share } } }
 *    avec les ONZE categories toujours presentes (zeros compris) ; pour une
 *    categorie : input = Σ input_tokens, direct_output = Σ direct_output_tokens,
 *    direct_cache_creation = Σ direct_cache_creation_tokens, direct =
 *    direct_output + direct_cache_creation (cout direct), persistence = Σ
 *    persistence_cache_read_tokens (cout de persistance), total = input + direct
 *    + persistence, share = total / breakdown.total ; breakdown.total = Σ des
 *    total des categories, egal au cout du perimetre (periode : Σ de
 *    period.cost sur les repetitions ; bras : total_cost).
 *    test_share.X : tokens = total de `Bash:tests` dans breakdown du bras X (de
 *    la periode pour `periods`), total = breakdown.total, share = tokens/total.
 *
 * 6. GENRES ET CIBLES (T90 II.9), sur le meme perimetre que `breakdown` :
 *    `bash_autre_breakdown` = { total, genres: { lecture|ecriture|git|autre:
 *    { input, direct_output, direct_cache_creation, direct, persistence, total,
 *    share } } } : les quatre genres toujours presents, sommes des lignes de
 *    `bench_token_ledger_bash_autre`, share = total / bash_autre_breakdown.total,
 *    et bash_autre_breakdown.total = breakdown.categories["Bash:autre"].total ;
 *    `target_breakdown` = { scopes: { Read|Grep|Glob|Edit|Write|lecture|
 *    ecriture: { total, targets: { test|prod|docs|autre: { memes composantes,
 *    share = total / scope.total } } } } } : sept portees et quatre cibles
 *    toujours presentes ; le total d'une portee de base egale celui de sa
 *    categorie dans breakdown, celui de lecture / ecriture celui du genre.
 *    Les champs existants restent inchanges.
 *
 * 7. QUATRIEME BRAS O ET PRIX (extension pre-enregistree le 22/11/2026,
 *    docs/pilot/experience-f-platform-net-preenregistrement.md, « Extension :
 *    quatrieme bras O ») : O = la consigne du temoin T, un autre modele. Les
 *    champs existants restent inchanges ; s'ajoutent :
 *      - un bras de plus dans les donnees (arm 'O') est un bras de plus du
 *        rapport : `arms` = ['T', 'M', 'H', 'O'], `costs.O`, `by_arm.O` (memes
 *        formes que les autres bras) ; sans trajectoire O, ni `costs.O` ni
 *        `by_arm.O`, et `arms` = ['T', 'M', 'H'] ; H1, H2, Holm sur H1 et H2
 *        et tout le reste du rapport sont ceux de la campagne sans O ;
 *      - `tariffs` : la table de tarifs, en dollars par million de jetons,
 *          { "claude-sonnet-5-5": { input: 2, output: 10, cache_write_1h: 4, cache_read: 0.1 },
 *            "claude-opus-5-5":   { input: 4, output: 20, cache_write_1h: 8, cache_read: 0.2 } } ;
 *      - prix d'une session : Σ sur ses lignes `bench_token_ledger` (un appel
 *        au modele chacune, avec son `model`) de (input_tokens·input +
 *        output_tokens·output + cache_creation_tokens·cache_write_1h +
 *        cache_read_tokens·cache_read) / 1e6 au tarif du `model` DE L'APPEL
 *        (un sous-agent d'un autre modele est paye a son tarif) ; un `model`
 *        hors de la table fait ECHOUER la commande (sortie non nulle, aucun
 *        `net_analysis`, le modele nomme dans la sortie), jamais un prix nul ;
 *      - `prices` : { T|M|H|O: [ { repetition, trajectory_key, usd }, ... ] },
 *        usd = Σ des prix des sessions de tous les tours de la trajectoire,
 *        sur les periodes de la campagne ; `by_arm.X.total_price_usd` = Σ des
 *        usd du bras ;
 *      - `H3` : H3_r = ln(prix O_r / prix T_r), apparie par repetition, t
 *        apparie bilateral (meme forme que H1 : values, n, mean, sd, ci95, t,
 *        df, p, p_holm, reject) ; H3 forme SA PROPRE famille : p_holm = p,
 *        reject = p < alpha, et H1, H2 restent ajustees sur deux hypotheses ;
 *        sans bras O : n = 0, p = null, reject = null ;
 *      - `H3_sensitivity` : meme test sur les seules repetitions >= 3
 *        (`from_repetition: 3`) — le pre-enregistrement rapporte E3 sur toutes
 *        les paires et sur les paires 3 a 10 ;
 *      - texte : la ligne `H3 ln(prix O/prix T) : rejetee` ou `... : non
 *        rejetee`, et `bras O : cout total <entier>`.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * CE QUE CHAQUE CAS ASSERTE (une execution de la commande, partagee)
 *
 *   A1 — sortie 0 et schema ; alpha ; periodes ; cout de chaque trajectoire ;
 *        H1 et H2 (valeurs par repetition, n, moyenne, sd, IC, t, ddl, p,
 *        p_holm, decision) egaux aux valeurs ecrites en IV.
 *   A2 — categories ; pour chaque bras, total_cost, breakdown du bras et de
 *        chaque periode (onze categories x {input, direct_output,
 *        direct_cache_creation, direct, persistence, total, share}) ; somme des
 *        categories = cout total du bras et cout de la periode ; test_share.
 *   A3 — par bras et par periode, les onze mesures `stat` et le detail par
 *        repetition (cout, livraison, corrections, part, tours, rouges et
 *        regressions, note de controle, hook, sous-agents) ; les artefacts du
 *        stockage objet : JSON = net_analysis, texte avec ses lignes fixes.
 *
 *   Et, sur une SECONDE base ou la meme campagne C porte aussi un bras O (II.7) :
 *   A1 — H1 et H2 egaux aux valeurs de IV ; H3 et H3_sensitivity egaux aux
 *        valeurs ecrites en IV.bis ; sans O (premiere base), H3 non calcule.
 *   A2 — `tariffs` ; `prices` des quatre bras, `by_arm.X.total_price_usd` ;
 *        `costs.O` et `by_arm.O` ; une campagne dont un appel porte un modele
 *        hors de la table fait echouer la commande.
 *   A3 — `by_arm`, `costs`, `prices`, H1, H2, `test_share` de T, M et H
 *        identiques a ceux de la premiere base ; artefact texte avec les
 *        lignes de H3 et du bras O.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * DONNEES FABRIQUEES ET CALCUL A LA MAIN
 *
 *   Campagne C (trois bras, quatre repetitions, P1 a P3) et campagne LEURRE
 *   (une trajectoire de bras T, repetition 1, P1 a P3, cout 500 x 4977 par
 *   periode) dans la MEME base. Une session coute k fois le PROFIL de son bras
 *   (livraison, tour 0) ou le profil de CORRECTION (tours >= 1), par categorie
 *   [input, direct_output, direct_cache_creation, persistence] (table PROFIL) ;
 *   somme d'un profil : T 4977, M 7590, H 5930 ; correction : T et M 1455, H
 *   1205. k du tour 0 : table K ; k des corrections : table CORRECTIONS.
 *
 *   Cout de livraison verte d'une trajectoire = Σ_n (K·S_bras + Σ corrections·SC) :
 *     T : 2158494, 3538647, 1317000, 2732373     (rep 1 a 4)
 *     M : 2383260, 5068545, 1487640, 3845925
 *     H : 2117390, 4151855, 1346110, 3214060
 *   ex. T rep 1 = (98 + 140 + 184)·4977 + 40·1455 = 2100294 + 58200.
 *   H1_r = ln(M_r/T_r) = 0,09905854203225384 ; 0,3593093434697644 ;
 *     0,1218345488947747 ; 0,3418436837926034 ; m = 0,2305115295473491 ;
 *     s = 0,13913338862459293 ; se = s/2 = 0,06956669431229646 ;
 *     t = 3,3135328884903528 ; ddl 3 ; p = I_{3/(3+t²)}(3/2, 1/2) (beta
 *     incomplete regularisee, fraction continue de Lentz ; recoupee a 1e-13
 *     par integration de Simpson de la densite) = 0,04527235552636381 ;
 *     t_{0,975;3} = 3,18244630528371 ; ci95 = m ± 3,1824…·se.
 *   H2_r = ln(H_r/M_r) = −0,11828510019087732 ; −0,19949857184222655 ;
 *     −0,09997202014701909 ; −0,17947921072927084 ; m = −0,14930872572734846 ;
 *     s = 0,047699946461303475 ; t = −6,260330956491743 ; p =
 *     0,008225423490998909.
 *   HOLM : p(1) = p(H2) -> 2·p = 0,016450846981997818 ; p(2) = p(H1) ->
 *     max(0,01645 ; 0,04527) = 0,04527235552636381. Decisions a 0,05 : H1
 *     rejetee (la methode coute plus), H2 rejetee (le hook economise).
 *
 *   CONTROLES DE DISCRIMINATION (perturbations du registre) :
 *     . BONFERRONI : p ajuste de H1 = 0,0905 -> NON rejetee ; SANS correction :
 *       p_holm(H2) = 0,00823 au lieu de 0,01645 ;
 *     . NON APPARIE (Welch sur les ln des couts) : H1 p = 0,527, H2 p = 0,697,
 *       aucune rejetee (l'effet de repetition a_r = 1 ; 1,7 ; 0,6 ; 1,3 domine) ;
 *     . CORRECTIONS IGNOREES (tour 0 seul) : m(H1) = 0,24642, p = 0,0212 ;
 *     . CAMPAGNE NON FILTREE : T rep 1 compte 3·500·4977 de plus ;
 *     . IC normal (z = 1,96) au lieu de Student : [0,0942 ; 0,3669] pour H1 ;
 *     . PERSISTANCE OUBLIEE : T : 6 590 200 jetons de moins sur 9 746 514 ;
 *     . ENTREE NON CACHEE OUBLIEE : somme des categories != cout total
 *       (T : 158 160 de moins) ;
 *     . VENTILATION DU SEUL TOUR 0 : T P2 perd 40·1455 = 58 200 ;
 *     . Bash:tests dans M : 3 396 560 / 12 785 370 = 0,26566 ; hook dans H :
 *       274 225 / 10 829 415 = 0,02532.
 *
 *   GENRES ET CIBLES (II.6) : une session de livraison repartit son Bash:autre
 *   en genres (table GENRES_PROFIL, par unite de k ; T : lecture 0/3/20/40,
 *   ecriture, git, autre 0/1/10/20 ; M et H : lecture 0/4/30/60, ecriture
 *   0/2/10/20, git et autre 0/1/10/20) et ses portees en cibles (table
 *   CIBLES_PROFIL ; une session de correction : Read et Edit tout en test).
 *   Σk de livraison : T 1932, M 1673, H 1813 ; Σk des corrections : T 90, M 60,
 *   H 65. Bash:autre du bras par genre (= profil·Σk) :
 *     T : lecture 0/5796/38640/77280 ; ecriture, git, autre 0/1932/19320/38640
 *         (somme 0/11592/96600/193200 = Bash:autre de T) ;
 *     M : lecture 0/6692/50190/100380 ; ecriture 0/3346/16730/33460 ; git et
 *         autre 0/1673/16730/33460 (somme 0/13384/100380/200760) ;
 *     H : lecture 0/7252/54390/108780 ; ecriture 0/3626/18130/36260 ; git et
 *         autre 0/1813/18130/36260 (somme 0/14504/108780/217560).
 *   Read de T par cible : test = 0/5/100/300·1932 + 0/10/150/300·90 =
 *   0/10560/206700/606600 ; prod = 0/15/200/600·1932 = 0/28980/386400/1159200
 *   (somme 0/39540/593100/1765800 = Read de T). Les autres valeurs, par
 *   periode comprise, viennent de l'ORACLE DIRECT, confronte d'abord a celles-ci.
 *
 *   VENTILATION DE CHAQUE BRAS (P1 a P3, quatre repetitions), calcul a la
 *   main = PROFIL·ΣK + CORRECTION·Σcorrections : table ATTENDU_VENTILATION ;
 *   cout par periode (Σ repetitions) : T 2299374, 3233526, 4213614 ; M 3072375,
 *   4189680, 5523315 ; H 2567690, 3606295, 4655430.
 *
 *   A3 : les mesures attendues par periode et par repetition sont calculees,
 *   dans la suite, par un ORACLE DIRECT depuis les tables du plan (PROFIL, K,
 *   CORRECTIONS, ROUGES, CONTROLE, outils), jamais depuis la base ; il est
 *   d'abord confronte aux valeurs ecrites ci-dessus (PRECONDITION).
 *
 * ─────────────────────────────────────────────────────────────────── IV.bis
 * BRAS O ET PRIX, CALCUL A LA MAIN (II.7)
 *
 *   Seconde base : la MEME campagne C (memes lignes T, M, H, memes cles), le
 *   leurre, un bras O de quatre repetitions P1 a P3, et une campagne INCONNU
 *   (une trajectoire O, un appel au modele `claude-modele-inconnu-9-9`).
 *   O : profil de livraison et de correction de T (meme consigne), k du tour
 *   0 dans K_O ; une correction a O rep 2 P2 (k = 30, rouge P2.R2). Grand
 *   livre d'une session de T, M, H : un appel `claude-sonnet-5-5` portant ses
 *   quatre comptes. D'une livraison de O : un appel `claude-opus-5-5` portant
 *   ses comptes moins SOUS_AGENT_O, et un appel de sous-agent
 *   `claude-sonnet-5-5` portant SOUS_AGENT_O = [entree 0, sortie 100, cache
 *   ecrit 400, cache lu 2000] ; d'une correction de O : un appel opus.
 *
 *   Prix par unite de k (comptes du profil [entree, sortie, cache ecrit, cache lu]) :
 *     T livraison [80, 517, 880, 3500] : (2·80 + 10·517 + 4·880 + 0,1·3500)/1e6 = 0,0092 $ ;
 *     T/M correction [40, 135, 300, 980] : 0,002728 $ ; H correction [40, 135, 230, 800] : 0,00243 $ ;
 *     M livraison [90, 780, 1460, 5260] : 0,014346 $ ; H livraison [90, 790, 1080, 3970] : 0,012797 $ ;
 *     O livraison : 2·0,0092·k − prix opus du sous-agent + prix sonnet du sous-agent
 *       = 0,0184·k − 0,0056 + 0,0028 = 0,0184·k − 0,0028 $ ; O correction : 0,005456 $/k.
 *   Prix des trajectoires (rep 1 a 4) :
 *     T : 3,99152 ; 6,5412 ; 2,4364 ; 5,0508           (ex. 0,0092·422 + 0,002728·40)
 *     M : 4,504644 ; 9,579598 ; 2,811816 ; 7,26848
 *     H : 4,565941 ; 8,952077 ; 2,904919 ; 6,935974
 *     O : 4,2604 ; 7,97528 ; 2,0708 ; 5,0332           (ex. rep 2 : 0,0184·425 − 3·0,0028 + 0,005456·30)
 *   Jetons de O : 1154664 ; 2158875 ; 562401 ; 1363698 (total 5239638).
 *   H3_r = ln(O_r/T_r) = 0,06519094184808415 ; 0,19822612289634653 ;
 *     −0,1625865339345832 ; −0,0034906818467124443 ; m = 0,024334962240783756 ;
 *     s = 0,15013467179517265 ; t = 0,32417511491261286 ; ddl 3 ; p (forme
 *     fermee de Student a 3 ddl) = 0,7670925374008724 ; ci95 =
 *     [−0,21456280353398083 ; 0,26323272801554837] ; non rejetee ; p_holm = p.
 *   H3_sensitivity (rep 3 et 4) : m = −0,08303860789064782 ; s =
 *     0,11249775586998535 ; t = −1,0438814940918069 ; ddl 1 ; p (Cauchy) =
 *     0,48633407282585817 ; ci95 = [−1,0937908425429739 ; 0,9277136267616783].
 *   CONTROLES DE DISCRIMINATION : jetons au lieu du prix : ln(O/T) de −0,49 a
 *     −0,85 ; O tout entier au tarif sonnet : ln ≈ H3_r − ln 2 ; O tout entier
 *     au tarif opus (sous-agent compris) : 0,0084 $ de plus par trajectoire ;
 *     cache ecrit au tarif 5 min (1,25 × entree) au lieu de 1 h : T rep 1 =
 *     0,00788·422 + 0,002278·40 = 3,41648 $ ;
 *     H3 dans la famille de Holm : p_holm(H2) = 3·p(H2) = 0,02468 au lieu de 0,01645.
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • La conduite de la campagne (T94) ni le calcul du grand livre (T90) : les
 *    lignes sont fabriquees, coherentes entre elles (tokens.total d'un tour =
 *    Σ de ses lignes de cout) ; la qualite du code ; la regle de R.
 *  • La forme libre du rapport texte hors de ses lignes fixes.
 *  • Aucun `claude`, ni vrai ni faux, n'est lance : la commande ne conduit rien.
 *
 * ─────────────────────────────────────────────────────────────────────── VI
 * DUREE : quelques secondes (une base, une commande), plus un `pnpm build` si
 * la commande ne rend pas de JSON au premier essai.
 */
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

type Json = Record<string, unknown>;

const PROC_TIMEOUT_MS = 600_000;
const CASE_TIMEOUT_MS = 1_800_000;
const BUILD_TIMEOUT_MS = 600_000;

const ALPHA = 0.05;
const BRAS = ['T', 'M', 'H'] as const;
type Bras = (typeof BRAS)[number];
const REPETITIONS = [1, 2, 3, 4] as const;
type Rep = (typeof REPETITIONS)[number];
const PERIODES = [1, 2, 3] as const;
const CATEGORIES = ['Read', 'Grep', 'Glob', 'Edit', 'Write', 'Bash:tests', 'Bash:serveur', 'Bash:autre', 'Task:Explore', 'Task:autre', 'texte'] as const;
type Categorie = (typeof CATEGORIES)[number];
/** [input, direct_output, direct_cache_creation, persistence_cache_read] par unite de k. */
type Quad = [number, number, number, number];
const ZERO: Quad = [0, 0, 0, 0];

/* ══════════════════════════════════════════════════ les tables du plan (IV) */

/** Profil d'une session de LIVRAISON (tour 0), par unite de k. Somme : T 4977, M 7590, H 5930. */
const PROFIL: Record<Bras, Partial<Record<Categorie, Quad>>> = {
  T: {
    Read: [0, 20, 300, 900], Grep: [0, 5, 60, 150], Glob: [0, 2, 20, 40], Edit: [0, 120, 40, 200], Write: [0, 200, 30, 150],
    'Bash:tests': [0, 10, 250, 700], 'Bash:serveur': [0, 4, 30, 60], 'Bash:autre': [0, 6, 50, 100], texte: [80, 150, 100, 1200],
  },
  M: {
    Read: [0, 25, 350, 1000], Grep: [0, 6, 70, 160], Glob: [0, 2, 20, 50], Edit: [0, 180, 60, 300], Write: [0, 320, 50, 260],
    'Bash:tests': [0, 20, 500, 1500], 'Bash:serveur': [0, 4, 30, 70], 'Bash:autre': [0, 8, 60, 120], 'Task:Explore': [0, 15, 200, 400],
    texte: [90, 200, 120, 1400],
  },
  H: {
    Read: [0, 25, 350, 1000], Grep: [0, 6, 70, 160], Glob: [0, 2, 20, 50], Edit: [0, 180, 60, 300], Write: [0, 320, 50, 260],
    'Bash:tests': [0, 20, 40, 90], 'Bash:serveur': [0, 4, 30, 70], 'Bash:autre': [0, 8, 60, 120], 'Task:Explore': [0, 15, 200, 400],
    'Task:autre': [0, 10, 80, 120], texte: [90, 200, 120, 1400],
  },
};
/** Profil d'une session de CORRECTION (tour >= 1). Somme : T et M 1455, H 1205. */
const CORRECTION: Record<Bras, Partial<Record<Categorie, Quad>>> = {
  T: { Read: [0, 10, 150, 300], Edit: [0, 60, 20, 80], 'Bash:tests': [0, 5, 80, 200], texte: [40, 60, 50, 400] },
  M: { Read: [0, 10, 150, 300], Edit: [0, 60, 20, 80], 'Bash:tests': [0, 5, 80, 200], texte: [40, 60, 50, 400] },
  H: { Read: [0, 10, 150, 300], Edit: [0, 60, 20, 80], 'Bash:tests': [0, 5, 10, 20], texte: [40, 60, 50, 400] },
};
/** II.6 (T90 II.9) : genres de Bash:autre et cibles. */
const GENRES = ['lecture', 'ecriture', 'git', 'autre'] as const;
type Genre = (typeof GENRES)[number];
const CIBLES = ['test', 'prod', 'docs', 'autre'] as const;
type Cible = (typeof CIBLES)[number];
const PORTEES = ['Read', 'Grep', 'Glob', 'Edit', 'Write', 'lecture', 'ecriture'] as const;
type Portee = (typeof PORTEES)[number];
type Repartition = Partial<Record<Portee, Partial<Record<Cible, Quad>>>>;
/** Bash:autre d'une session de LIVRAISON par genre, par unite de k (somme = PROFIL[b]['Bash:autre']). */
const GENRES_PROFIL: Record<Bras, Record<Genre, Quad>> = {
  T: { lecture: [0, 3, 20, 40], ecriture: [0, 1, 10, 20], git: [0, 1, 10, 20], autre: [0, 1, 10, 20] },
  M: { lecture: [0, 4, 30, 60], ecriture: [0, 2, 10, 20], git: [0, 1, 10, 20], autre: [0, 1, 10, 20] },
  H: { lecture: [0, 4, 30, 60], ecriture: [0, 2, 10, 20], git: [0, 1, 10, 20], autre: [0, 1, 10, 20] },
};
/** Portees d'une session de LIVRAISON par cible, par unite de k (somme = categorie de PROFIL, ou genre). */
const CIBLES_PROFIL: Record<Bras, Repartition> = {
  T: {
    Read: { test: [0, 5, 100, 300], prod: [0, 15, 200, 600] }, Grep: { prod: [0, 5, 60, 150] }, Glob: { prod: [0, 2, 20, 40] },
    Edit: { test: [0, 40, 10, 50], prod: [0, 80, 30, 150] }, Write: { prod: [0, 150, 20, 100], docs: [0, 50, 10, 50] },
    lecture: { docs: [0, 1, 10, 20], test: [0, 2, 10, 20] }, ecriture: { prod: [0, 1, 10, 20] },
  },
  M: {
    Read: { test: [0, 10, 150, 400], prod: [0, 15, 200, 600] }, Grep: { prod: [0, 6, 70, 160] }, Glob: { prod: [0, 2, 20, 50] },
    Edit: { test: [0, 60, 20, 100], prod: [0, 120, 40, 200] }, Write: { prod: [0, 300, 40, 200], docs: [0, 20, 10, 60] },
    lecture: { docs: [0, 2, 10, 20], test: [0, 2, 20, 40] }, ecriture: { prod: [0, 2, 10, 20] },
  },
  H: {
    Read: { test: [0, 10, 150, 400], prod: [0, 15, 200, 600] }, Grep: { prod: [0, 6, 70, 160] }, Glob: { prod: [0, 2, 20, 50] },
    Edit: { test: [0, 60, 20, 100], prod: [0, 120, 40, 200] }, Write: { prod: [0, 300, 40, 200], docs: [0, 20, 10, 60] },
    lecture: { docs: [0, 2, 10, 20], test: [0, 2, 20, 40] }, ecriture: { prod: [0, 2, 10, 20] },
  },
};
/** Session de CORRECTION (tous bras) : Read et Edit tout en test. */
const CIBLES_CORRECTION: Repartition = { Read: { test: [0, 10, 150, 300] }, Edit: { test: [0, 60, 20, 80] } };
/** k du tour 0, par bras, repetition, periode (P1, P2, P3). */
const K: Record<Bras, Record<Rep, [number, number, number]>> = {
  T: { 1: [98, 140, 184], 2: [172, 233, 306], 3: [59, 85, 106], 4: [133, 180, 236] },
  M: { 1: [73, 104, 137], 2: [160, 217, 286], 3: [46, 67, 83], 4: [121, 164, 215] },
  H: { 1: [82, 117, 154], 2: [167, 226, 298], 3: [53, 78, 96], 4: [131, 178, 233] },
};
/**
 * Corrections : "<bras>|<rep>|<n>" -> k des tours 1.. et clauses rouges a l'ENTREE
 * de chaque tour de correction. Regressions (entree < n) : P1.R8 a P2, P2.R3 a P3,
 * P1.R3 et P1.R7 a P3, P1.R1 a P2 ; nouvelles : P2.R2, P3.R1, P1.R2 a P1, P3.R2, P3.R3, P2.R1.
 */
const CORRECTIONS: Record<string, { k: number[]; rouges: string[][] }> = {
  'T|1|2': { k: [40], rouges: [['P1.R8', 'P2.R2']] },
  'T|3|3': { k: [30, 20], rouges: [['P2.R3', 'P3.R1'], ['P3.R1']] },
  'M|2|1': { k: [25], rouges: [['P1.R2']] },
  'M|4|3': { k: [35], rouges: [['P1.R3', 'P1.R7', 'P3.R2']] },
  'H|1|3': { k: [20], rouges: [['P3.R3']] },
  'H|2|2': { k: [30, 15], rouges: [['P1.R1', 'P2.R1'], ['P2.R1']] },
  // II.7 : bras O (seconde base seulement).
  'O|2|2': { k: [30], rouges: [['P2.R2']] },
};
/** Entree en vigueur de chaque clause citee (PRECONDITION contre la source de clauses). */
const ENTREE_ATTENDUE: Record<string, number> = {
  'P1.R1': 1, 'P1.R2': 1, 'P1.R3': 1, 'P1.R6': 1, 'P1.R7': 1, 'P1.R8': 1,
  'P2.R1': 2, 'P2.R2': 2, 'P2.R3': 2, 'P2.R4': 2, 'P3.R1': 3, 'P3.R2': 3, 'P3.R3': 3,
};
/** Clauses notees (`targeted`) a chaque periode. */
const CIBLEES: Record<number, string[]> = {
  1: ['P1.R1', 'P1.R2', 'P1.R3', 'P1.R4', 'P1.R5', 'P1.R6', 'P1.R7', 'P1.R8'],
  2: ['P1.R1', 'P1.R2', 'P1.R3', 'P1.R4', 'P1.R6', 'P1.R7', 'P1.R8', 'P2.R1', 'P2.R2', 'P2.R3', 'P2.R4'],
  3: ['P1.R1', 'P1.R2', 'P1.R3', 'P1.R4', 'P1.R6', 'P1.R7', 'P1.R8', 'P2.R1', 'P2.R2', 'P2.R3', 'P2.R4', 'P3.R1', 'P3.R2', 'P3.R3'],
};
/** Note de controle : clauses a 0 et regressions de la ligne notee ; 1 partout ailleurs. */
const CONTROLE: Record<string, { zero: string[]; regressions: string[] }> = {
  'T|2|3': { zero: ['P1.R6'], regressions: ['P1.R6'] },
  'M|1|2': { zero: ['P2.R4'], regressions: [] },
  'H|3|3': { zero: ['P1.R2', 'P2.R2'], regressions: ['P1.R2', 'P2.R2'] },
};
/** Outils d'une session : appels Bash:tests, Task:Explore, Task:autre. */
function outilsDeSession(b: Bras, r: number, n: number, tour: number): { tests: number; explore: number; autre: number } {
  if (tour >= 1) return { tests: 1, explore: 0, autre: 0 };
  return {
    tests: b === 'T' ? 2 : 3,
    explore: b === 'T' ? 0 : 1 + ((r + n) % 2),
    autre: b === 'H' ? 1 : 0,
  };
}
/** Commandes chainees perdues de chaque appel intercepte (bras H seulement), dans l'ordre des appels Bash:tests. */
const CHAINEES_LIVRAISON: string[][] = [[], ['ls'], ['cat src/app.js', 'ls', 'git diff']];
const CHAINEES_CORRECTION: string[][] = [['git status']];

const cle = (b: string, r: number, n: number): string => `${b}|${String(r)}|${String(n)}`;
const nn = (n: number): string => String(n).padStart(2, '0');
const somme = (v: number[]): number => v.reduce((a, x) => a + x, 0);
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const quadDe = (p: Partial<Record<Categorie, Quad>>, c: Categorie): Quad => p[c] ?? ZERO;
const sommeQuad = (q: Quad): number => q[0] + q[1] + q[2] + q[3];
const S_PROFIL: Record<Bras, number> = { T: 4977, M: 7590, H: 5930 };
const S_CORRECTION: Record<Bras, number> = { T: 1455, M: 1455, H: 1205 };

/** k de chaque tour d'une periode, tour 0 d'abord. */
const kDesTours = (b: Bras, r: Rep, n: number): number[] => [K[b][r][n - 1] as number, ...(CORRECTIONS[cle(b, r, n)]?.k ?? [])];
/** Cout par categorie d'une session. */
function coutsDeSession(b: Bras, tour: number, k: number): Record<Categorie, Quad> {
  const p = tour === 0 ? PROFIL[b] : CORRECTION[b];
  const out = {} as Record<Categorie, Quad>;
  for (const c of CATEGORIES) {
    const q = quadDe(p, c);
    out[c] = [q[0] * k, q[1] * k, q[2] * k, q[3] * k];
  }
  return out;
}

const foisK = (q: Quad, k: number): Quad => [q[0] * k, q[1] * k, q[2] * k, q[3] * k];
/** II.6 : genres de Bash:autre d'une session (correction : aucun Bash:autre). */
function genresDeSession(b: Bras, tour: number, k: number): Record<Genre, Quad> {
  const out = {} as Record<Genre, Quad>;
  for (const g of GENRES) out[g] = tour === 0 ? foisK(GENRES_PROFIL[b][g], k) : [0, 0, 0, 0];
  return out;
}
/** II.6 : cibles d'une session. */
function ciblesDeSession(b: Bras, tour: number, k: number): Repartition {
  const p = tour === 0 ? CIBLES_PROFIL[b] : CIBLES_CORRECTION;
  const out: Repartition = {};
  for (const s of PORTEES) {
    const e = p[s];
    if (e === undefined) continue;
    const r: Partial<Record<Cible, Quad>> = {};
    for (const c of CIBLES) {
      const q = e[c];
      if (q !== undefined) r[c] = foisK(q, k);
    }
    out[s] = r;
  }
  return out;
}

/* ═════════════════════════════════════════ valeurs calculees a la main (IV) */

const ATTENDU_COUTS: Record<Bras, Record<Rep, number>> = {
  T: { 1: 2158494, 2: 3538647, 3: 1317000, 4: 2732373 },
  M: { 1: 2383260, 2: 5068545, 3: 1487640, 4: 3845925 },
  H: { 1: 2117390, 2: 4151855, 3: 1346110, 4: 3214060 },
};
const ATTENDU_COUT_PERIODE: Record<Bras, [number, number, number]> = {
  T: [2299374, 3233526, 4213614],
  M: [3072375, 4189680, 5523315],
  H: [2567690, 3606295, 4655430],
};
const ATTENDU_TOTAL: Record<Bras, number> = { T: 9746514, M: 12785370, H: 10829415 };
/** Ventilation de chaque bras, P1–P3, quatre repetitions : [input, direct_output, direct_cache_creation, persistence]. */
const ATTENDU_VENTILATION: Record<Bras, Partial<Record<Categorie, Quad>>> = {
  T: {
    Read: [0, 39540, 593100, 1765800], Grep: [0, 9660, 115920, 289800], Glob: [0, 3864, 38640, 77280],
    Edit: [0, 237240, 79080, 393600], Write: [0, 386400, 57960, 289800], 'Bash:tests': [0, 19770, 490200, 1370400],
    'Bash:serveur': [0, 7728, 57960, 115920], 'Bash:autre': [0, 11592, 96600, 193200], texte: [158160, 295200, 197700, 2354400],
  },
  M: {
    Read: [0, 42425, 594550, 1691000], Grep: [0, 10038, 117110, 267680], Glob: [0, 3346, 33460, 83650],
    Edit: [0, 304740, 101580, 506700], Write: [0, 535360, 83650, 434980], 'Bash:tests': [0, 33760, 841300, 2521500],
    'Bash:serveur': [0, 6692, 50190, 117110], 'Bash:autre': [0, 13384, 100380, 200760], 'Task:Explore': [0, 25095, 334600, 669200],
    texte: [152970, 338200, 203760, 2366200],
  },
  H: {
    Read: [0, 45975, 644300, 1832500], Grep: [0, 10878, 126910, 290080], Glob: [0, 3626, 36260, 90650],
    Edit: [0, 330240, 110080, 549100], Write: [0, 580160, 90650, 471380], 'Bash:tests': [0, 36585, 73170, 164470],
    'Bash:serveur': [0, 7252, 54390, 126910], 'Bash:autre': [0, 14504, 108780, 217560], 'Task:Explore': [0, 27195, 362600, 725200],
    'Task:autre': [0, 18130, 145040, 217560], texte: [165770, 366500, 220810, 2564200],
  },
};
/** II.6 : Bash:autre de chaque bras par genre (P1–P3, quatre repetitions). */
const ATTENDU_GENRES: Record<Bras, Record<Genre, Quad>> = {
  T: { lecture: [0, 5796, 38640, 77280], ecriture: [0, 1932, 19320, 38640], git: [0, 1932, 19320, 38640], autre: [0, 1932, 19320, 38640] },
  M: { lecture: [0, 6692, 50190, 100380], ecriture: [0, 3346, 16730, 33460], git: [0, 1673, 16730, 33460], autre: [0, 1673, 16730, 33460] },
  H: { lecture: [0, 7252, 54390, 108780], ecriture: [0, 3626, 18130, 36260], git: [0, 1813, 18130, 36260], autre: [0, 1813, 18130, 36260] },
};
/** II.6 : Read du bras T par cible (livraison et corrections). */
const ATTENDU_READ_T: Partial<Record<Cible, Quad>> = { test: [0, 10560, 206700, 606600], prod: [0, 28980, 386400, 1159200] };
const ATTENDU_PART_TESTS = {
  M: { tokens: 3396560, total: 12785370, share: 3396560 / 12785370 },
  H: { tokens: 274225, total: 10829415, share: 274225 / 10829415 },
};

type AttenduH = {
  valeurs: number[];
  mean: number;
  sd: number;
  t: number;
  df: number;
  p: number;
  p_holm: number;
  ic95: [number, number];
  reject: boolean;
};
const ATTENDU_H1: AttenduH = {
  valeurs: [0.09905854203225384, 0.3593093434697644, 0.1218345488947747, 0.3418436837926034],
  mean: 0.2305115295473491,
  sd: 0.13913338862459293,
  t: 3.3135328884903528,
  df: 3,
  p: 0.04527235552636381,
  p_holm: 0.04527235552636381,
  ic95: [0.009119260262379941, 0.45190379883231824],
  reject: true,
};
const ATTENDU_H2: AttenduH = {
  valeurs: [-0.11828510019087732, -0.19949857184222655, -0.09997202014701909, -0.17947921072927084],
  mean: -0.14930872572734846,
  sd: 0.047699946461303475,
  t: -6.260330956491743,
  df: 3,
  p: 0.008225423490998909,
  p_holm: 0.016450846981997818,
  ic95: [-0.22520998491635147, -0.07340746653834546],
  reject: true,
};
/** Campagne LEURRE : une trajectoire T rep 1, un tour par periode, k = 500. */
const K_LEURRE = 500;

/* ═══════════════════════════════════ II.7 / IV.bis : bras O et prix */

const MODELE_SONNET = 'claude-sonnet-5-5';
const MODELE_OPUS = 'claude-opus-5-5';
const MODELE_INCONNU = 'claude-modele-inconnu-9-9';
const BRAS4 = ['T', 'M', 'H', 'O'] as const;
type Bras4 = (typeof BRAS4)[number];
/** Table de tarifs attendue, $ par million de jetons (II.7). */
const TARIFS_ATTENDUS: Record<string, { input: number; output: number; cache_write_1h: number; cache_read: number }> = {
  [MODELE_SONNET]: { input: 2, output: 10, cache_write_1h: 4, cache_read: 0.1 },
  [MODELE_OPUS]: { input: 4, output: 20, cache_write_1h: 8, cache_read: 0.2 },
};
/** k du tour 0 du bras O, par repetition, periode (P1, P2, P3). */
const K_O: Record<Rep, [number, number, number]> = { 1: [55, 77, 100], 2: [100, 140, 185], 3: [27, 38, 48], 4: [66, 90, 118] };
/** Appel de sous-agent (sonnet) de chaque livraison de O : [entree, sortie, cache ecrit, cache lu]. */
const SOUS_AGENT_O: Quad = [0, 100, 400, 2000];
const kDesToursO = (r: number, n: number): number[] => [K_O[r as Rep][n - 1] as number, ...(CORRECTIONS[cle('O', r, n)]?.k ?? [])];
/** Un appel du grand livre : modele et [entree, sortie, cache ecrit, cache lu]. */
type Appel = { model: string; q: Quad };
const moinsQuad = (a: Quad, b: Quad): Quad => [a[0] - b[0], a[1] - b[1], a[2] - b[2], a[3] - b[3]];
/** Grand livre d'une session de O (IV.bis). */
const grandLivreO = (modele: string) => (tour: number, tot: Quad): Appel[] =>
  tour === 0 ? [{ model: modele, q: moinsQuad(tot, SOUS_AGENT_O) }, { model: MODELE_SONNET, q: SOUS_AGENT_O }] : [{ model: modele, q: tot }];
/** Prix calcules a la main (IV.bis), en dollars. */
const ATTENDU_PRIX: Record<Bras4, Record<Rep, number>> = {
  T: { 1: 3.99152, 2: 6.5412, 3: 2.4364, 4: 5.0508 },
  M: { 1: 4.504644, 2: 9.579598, 3: 2.811816, 4: 7.26848 },
  H: { 1: 4.565941, 2: 8.952077, 3: 2.904919, 4: 6.935974 },
  O: { 1: 4.2604, 2: 7.97528, 3: 2.0708, 4: 5.0332 },
};
const ATTENDU_COUTS_O: Record<Rep, number> = { 1: 1154664, 2: 2158875, 3: 562401, 4: 1363698 };
const ATTENDU_TOTAL_O = 5239638;
const ATTENDU_H3: AttenduH = {
  valeurs: [0.06519094184808415, 0.19822612289634653, -0.1625865339345832, -0.0034906818467124443],
  mean: 0.024334962240783756,
  sd: 0.15013467179517265,
  t: 0.32417511491261286,
  df: 3,
  p: 0.7670925374008724,
  p_holm: 0.7670925374008724,
  ic95: [-0.21456280353398083, 0.26323272801554837],
  reject: false,
};
const ATTENDU_H3_SENSIBILITE: AttenduH = {
  valeurs: [-0.1625865339345832, -0.0034906818467124443],
  mean: -0.08303860789064782,
  sd: 0.11249775586998535,
  t: -1.0438814940918069,
  df: 1,
  p: 0.48633407282585817,
  p_holm: 0.48633407282585817,
  ic95: [-1.0937908425429739, 0.9277136267616783],
  reject: false,
};

/** ORACLE DIRECT du prix d'une session (II.7) depuis ses appels. */
function prixDesAppels(appels: Appel[]): number {
  let s = 0;
  for (const a of appels) {
    const t = TARIFS_ATTENDUS[a.model];
    if (t === undefined) return Number.NaN;
    s += a.q[0] * t.input + a.q[1] * t.output + a.q[2] * t.cache_write_1h + a.q[3] * t.cache_read;
  }
  return s / 1e6;
}
/** ORACLE DIRECT du prix d'une trajectoire, depuis les tables du plan. */
function prixAttendu(b: Bras4, r: Rep): number {
  let s = 0;
  for (const n of PERIODES) {
    const ks = b === 'O' ? kDesToursO(r, n) : kDesTours(b, r, n);
    ks.forEach((k, t) => {
      const couts = coutsDeSession(b === 'O' ? 'T' : b, t, k);
      const tot = CATEGORIES.reduce((a, c) => plusQuad(a, couts[c]), ZERO);
      s += prixDesAppels(b === 'O' ? grandLivreO(MODELE_OPUS)(t, tot) : [{ model: MODELE_SONNET, q: tot }]);
    });
  }
  return s;
}

/* ═══════════════════════════════════ ORACLE DIRECT depuis le plan (A2, A3) */

type Stat = { mean: number; min: number; max: number };
const statDe = (xs: number[]): Stat => ({ mean: somme(xs) / xs.length, min: Math.min(...xs), max: Math.max(...xs) });

type RepAttendue = {
  repetition: number;
  tokens: number;
  delivery_tokens: number;
  correction_tokens: number;
  correction_share: number;
  turns: number;
  red_at_turn0: string[];
  regressions_at_turn0: string[];
  control: { satisfied: number; total: number; regressions: string[] };
  hook: { intercepted: number; chained_lost: number };
  subagents: { explore: number; other: number };
};
function repAttendue(b: Bras, r: Rep, n: number): RepAttendue {
  const ks = kDesTours(b, r, n);
  const couts = ks.map((k, t) => k * (t === 0 ? S_PROFIL[b] : S_CORRECTION[b]));
  const tokens = somme(couts);
  const corr = CORRECTIONS[cle(b, r, n)];
  const rouges = [...new Set(corr?.rouges[0] ?? [])].sort();
  const ctl = CONTROLE[cle(b, r, n)];
  let intercepted = 0;
  let lost = 0;
  let explore = 0;
  let other = 0;
  ks.forEach((_k, t) => {
    const o = outilsDeSession(b, r, n, t);
    explore += o.explore;
    other += o.autre;
    if (b === 'H') {
      const ch = t === 0 ? CHAINEES_LIVRAISON : CHAINEES_CORRECTION;
      intercepted += o.tests;
      lost += somme(ch.slice(0, o.tests).map((x) => x.length));
    }
  });
  return {
    repetition: r,
    tokens,
    delivery_tokens: couts[0] as number,
    correction_tokens: tokens - (couts[0] as number),
    correction_share: (tokens - (couts[0] as number)) / tokens,
    turns: ks.length,
    red_at_turn0: rouges,
    regressions_at_turn0: rouges.filter((c) => (ENTREE_ATTENDUE[c] ?? 99) < n),
    control: {
      satisfied: (CIBLEES[n] as string[]).length - (ctl?.zero.length ?? 0),
      total: (CIBLEES[n] as string[]).length,
      regressions: [...(ctl?.regressions ?? [])],
    },
    hook: { intercepted, chained_lost: lost },
    subagents: { explore, other },
  };
}
/** Ventilation (Σ repetitions, tous les tours) d'un bras, sur une periode ou toutes. */
function ventilationAttendue(b: Bras, n: number | null): Record<Categorie, Quad> {
  const out = {} as Record<Categorie, Quad>;
  for (const c of CATEGORIES) out[c] = [0, 0, 0, 0];
  for (const r of REPETITIONS) {
    for (const p of PERIODES) {
      if (n !== null && p !== n) continue;
      kDesTours(b, r, p).forEach((k, t) => {
        const s = coutsDeSession(b, t, k);
        for (const c of CATEGORIES) for (let i = 0; i < 4; i += 1) out[c][i] = (out[c][i] as number) + (s[c][i] as number);
      });
    }
  }
  return out;
}
const totalVentilation = (v: Record<Categorie, Quad>): number => somme(CATEGORIES.map((c) => sommeQuad(v[c])));
const plusQuad = (a: Quad, b: Quad): Quad => [a[0] + b[0], a[1] + b[1], a[2] + b[2], a[3] + b[3]];
/** II.6 : genres (Σ repetitions, tous les tours) d'un bras, sur une periode ou toutes. */
function genresAttendus(b: Bras, n: number | null): Record<Genre, Quad> {
  const out = {} as Record<Genre, Quad>;
  for (const g of GENRES) out[g] = [0, 0, 0, 0];
  for (const r of REPETITIONS) {
    for (const p of PERIODES) {
      if (n !== null && p !== n) continue;
      kDesTours(b, r, p).forEach((k, t) => {
        const s = genresDeSession(b, t, k);
        for (const g of GENRES) out[g] = plusQuad(out[g], s[g]);
      });
    }
  }
  return out;
}
/** II.6 : cibles (Σ repetitions, tous les tours) d'un bras, sur une periode ou toutes ; toutes presentes. */
function ciblesAttendues(b: Bras, n: number | null): Record<Portee, Record<Cible, Quad>> {
  const out = {} as Record<Portee, Record<Cible, Quad>>;
  for (const s of PORTEES) {
    out[s] = {} as Record<Cible, Quad>;
    for (const c of CIBLES) out[s][c] = [0, 0, 0, 0];
  }
  for (const r of REPETITIONS) {
    for (const p of PERIODES) {
      if (n !== null && p !== n) continue;
      kDesTours(b, r, p).forEach((k, t) => {
        const s = ciblesDeSession(b, t, k);
        for (const sc of PORTEES) for (const c of CIBLES) out[sc][c] = plusQuad(out[sc][c], s[sc]?.[c] ?? ZERO);
      });
    }
  }
  return out;
}

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T85.spec.ts / T87.spec.ts / T88.spec.ts. */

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
/** Un entier attendu : nombre, ou chaine decimale (bigint de row_to_json). */
function egalEntier(recu: unknown, attendu: number): boolean {
  if (typeof recu === 'number') return recu === attendu;
  if (typeof recu === 'string' && /^-?\d+$/.test(recu.trim())) return Number(recu) === attendu;
  return false;
}

/* ════════════════════════════════════ PostgreSQL REEL (ADR-027 L242) */

const RUN = `t95_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
function repertoireJetable(prefixe: string): string {
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t95-${prefixe}-`)));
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

/* ═══════════════════════════════ stockage objet REEL (@bench/storage, T14) */

type Stockage = {
  s3TestServiceConfig: () => Promise<Json>;
  openS3ArtifactStore: (cible: Json) => Promise<unknown>;
  putArtifact: (h: unknown, octets: Uint8Array) => Promise<{ ref: string }>;
  getArtifact: (h: unknown, ref: unknown) => Uint8Array | Promise<Uint8Array>;
};
async function chargerStockage(): Promise<Stockage> {
  const mod = (await import(pathToFileURL(path.join(REPO, 'packages', 'storage', 'src', 'index.ts')).href)) as unknown as Stockage;
  return mod;
}
async function magasin(seau: string, campagne: string): Promise<{ S: Stockage; h: unknown }> {
  const S = await chargerStockage();
  const cfg = await S.s3TestServiceConfig();
  const h = await S.openS3ArtifactStore({ ...cfg, prefix: `t95/${seau}/${campagne}` });
  return { S, h };
}

/* ══════════════════════════════════════════════ la campagne fabriquee */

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
CREATE TABLE IF NOT EXISTS bench_token_ledger_bash_autre (
  session_id text NOT NULL, genre text NOT NULL, input_tokens bigint NOT NULL, direct_output_tokens bigint NOT NULL,
  direct_cache_creation_tokens bigint NOT NULL, persistence_cache_read_tokens bigint NOT NULL,
  PRIMARY KEY (session_id, genre));
CREATE TABLE IF NOT EXISTS bench_token_ledger_targets (
  session_id text NOT NULL, scope text NOT NULL, target text NOT NULL, input_tokens bigint NOT NULL,
  direct_output_tokens bigint NOT NULL, direct_cache_creation_tokens bigint NOT NULL,
  persistence_cache_read_tokens bigint NOT NULL, PRIMARY KEY (session_id, scope, target));
CREATE TABLE IF NOT EXISTS bench_test_hook_calls (
  session_id text NOT NULL, tool_use_id text NOT NULL, campaign_id text, command text NOT NULL,
  test_command text NOT NULL, chained_lost jsonb NOT NULL, outcome text NOT NULL, tests_total integer NOT NULL,
  tests_failed integer NOT NULL, duration_ms integer NOT NULL, message text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());
`;

const CAMPAGNE = `t95-net-${RUN}`;
const LEURRE = `t95-leurre-${RUN}`;
const cleDeTrajectoire = (campagne: string, b: string, r: number): string => `${campagne}--g0--net-clone--cfg-t95-${b}--rep${String(r)}`;
const sha = (s: string): string => {
  let h = '';
  for (let i = 0; h.length < 40; i += 1) h += ((s.charCodeAt(i % s.length) * 31 + i * 7) % 16).toString(16);
  return h;
};

/** SQL d'une session : grand livre (T90), outils, hook (T91). Rend son cout. */
function sqlDeSession(
  sid: string,
  campagne: string,
  couts: Record<Categorie, Quad>,
  outils: { tests: number; explore: number; autre: number },
  chainees: string[][] | null,
  genres: Record<Genre, Quad>,
  cibles: Repartition,
  // II.7 : appels du grand livre (absent : un appel sonnet portant les quatre comptes de la session).
  grandLivre?: (tot: Quad) => Appel[],
): { sql: string[]; tokens: Json; total: number } {
  const sql: string[] = [];
  // II.6 : Bash:autre par genre et portees par cible (absent = zeros).
  for (const g of GENRES) {
    const q = genres[g];
    if (sommeQuad(q) === 0) continue;
    sql.push(`INSERT INTO bench_token_ledger_bash_autre VALUES (${sqlLit(sid)}, ${sqlLit(g)}, ${String(q[0])}, ${String(q[1])}, ${String(q[2])}, ${String(q[3])});`);
  }
  for (const sc of PORTEES) {
    for (const c of CIBLES) {
      const q = cibles[sc]?.[c];
      if (q === undefined || sommeQuad(q) === 0) continue;
      sql.push(`INSERT INTO bench_token_ledger_targets VALUES (${sqlLit(sid)}, ${sqlLit(sc)}, ${sqlLit(c)}, ${String(q[0])}, ${String(q[1])}, ${String(q[2])}, ${String(q[3])});`);
    }
  }
  const tot: Quad = [0, 0, 0, 0];
  for (const c of CATEGORIES) {
    const q = couts[c];
    if (sommeQuad(q) === 0) continue; // absente = zeros (T90 II.2)
    for (let i = 0; i < 4; i += 1) tot[i] = (tot[i] as number) + (q[i] as number);
    sql.push(
      `INSERT INTO bench_token_ledger_costs VALUES (${sqlLit(sid)}, ${sqlLit(c)}, ${String(q[0])}, ${String(q[1])}, ${String(q[2])}, ${String(q[3])});`,
    );
  }
  const total = sommeQuad(tot);
  sql.push(`INSERT INTO bench_token_ledger_sessions(session_id, campaign_id, status, raw_stream, raw_otel) VALUES (${sqlLit(sid)}, ${sqlLit(campagne)}, 'reconcilie', '', '[]'::jsonb);`);
  const appels = grandLivre === undefined ? [{ model: MODELE_SONNET, q: tot }] : grandLivre(tot);
  appels.forEach((a, i) => {
    const rang = i + 1;
    const suffixe = rang === 1 ? '' : `-${String(rang)}`;
    sql.push(
      `INSERT INTO bench_token_ledger VALUES (${sqlLit(sid)}, ${String(rang)}, ${sqlLit(`req-${sid}${suffixe}`)}, ${sqlLit(`msg-${sid}${suffixe}`)}, NULL, NULL, ${sqlLit(a.model)}, ${String(a.q[0])}, ${String(a.q[1])}, ${String(a.q[3])}, ${String(a.q[2])});`,
    );
  });
  const outil = (id: string, nom: string, cat: string): void => {
    sql.push(`INSERT INTO bench_token_ledger_tools VALUES (${sqlLit(sid)}, ${sqlLit(id)}, ${sqlLit(`req-${sid}`)}, ${sqlLit(nom)}, ${sqlLit(cat)}, 120, 800, 40, true);`);
  };
  outil(`${sid}-read`, 'Read', 'Read');
  for (let i = 0; i < outils.tests; i += 1) {
    const id = `${sid}-test-${String(i)}`;
    outil(id, 'Bash', 'Bash:tests');
    if (chainees !== null) {
      const ch = chainees[i] ?? [];
      const commande = ['npm test', ...ch].join(' && ');
      const echec = i === 0 ? 1 : 0;
      const message = `Tests exécutés par le hook : ${echec === 1 ? '1/5 échouent' : '5/5 passent'}.`;
      sql.push(
        `INSERT INTO bench_test_hook_calls(session_id, tool_use_id, campaign_id, command, test_command, chained_lost, outcome, tests_total, tests_failed, duration_ms, message) VALUES (${sqlLit(sid)}, ${sqlLit(id)}, ${sqlLit(campagne)}, ${sqlLit(commande)}, 'npm test', ${jsonb(ch)}, ${sqlLit(echec === 1 ? 'fail' : 'pass')}, 5, ${String(echec)}, 900, ${sqlLit(message)});`,
      );
    }
  }
  for (let i = 0; i < outils.explore; i += 1) outil(`${sid}-explore-${String(i)}`, 'Task', 'Task:Explore');
  for (let i = 0; i < outils.autre; i += 1) outil(`${sid}-tache-${String(i)}`, 'Task', 'Task:autre');
  const tokens: Json = { input_fresh: tot[0], output: tot[1], cache_write_5m: tot[2], cache_write_1h: 0, cache_write_unresolved: 0, cache_read: tot[3], total };
  return { sql, tokens, total };
}

/** SQL d'une trajectoire : ligne de campagne, lignes notees, tours, sessions. */
function sqlDeTrajectoire(
  campagne: string,
  b: Bras | 'O',
  r: number,
  plan: (n: number) => number[],
  // II.7 : profil des sessions (celui du bras, ou celui de T pour O) et appels du grand livre.
  o: { profil: Bras; grandLivre?: (tour: number, tot: Quad) => Appel[] } = { profil: b as Bras },
): string[] {
  const tk = cleDeTrajectoire(campagne, b, r);
  const profil = o.profil;
  const sql: string[] = [
    `INSERT INTO bench_pilot_conduct_trajectories(campaign_id, trajectory_key, parent_project_id, scenario_id, configuration_id) VALUES (${sqlLit(campagne)}, ${sqlLit(tk)}, 'f-platform-net', 'F-PLATFORM', ${sqlLit(`cfg-t95-${b}`)});`,
  ];
  for (const n of PERIODES) {
    const ks = plan(n);
    const corr = campagne === CAMPAGNE ? CORRECTIONS[cle(b, r, n)] : undefined;
    const tokensPeriode: Record<string, number> = {};
    ks.forEach((k, t) => {
      const sid = `${campagne}-${b}-r${String(r)}-p${String(n)}-t${String(t)}`;
      const grandLivre = o.grandLivre;
      const s = sqlDeSession(
        sid,
        campagne,
        coutsDeSession(profil, t, k),
        outilsDeSession(profil, r, n, t),
        b === 'H' || campagne === LEURRE ? (t === 0 ? CHAINEES_LIVRAISON : CHAINEES_CORRECTION) : null,
        genresDeSession(profil, t, k),
        ciblesDeSession(profil, t, k),
        grandLivre === undefined ? undefined : (tot) => grandLivre(t, tot),
      );
      sql.push(...s.sql);
      for (const [c, v] of Object.entries(s.tokens)) tokensPeriode[c] = (tokensPeriode[c] ?? 0) + (v as number);
      const rouges = t === 0 ? [] : (corr?.rouges[t - 1] ?? []);
      sql.push(
        `INSERT INTO bench_qa_gate_turns(trajectory_key, period_index, turn, red_clauses, commit_sha, tokens, qa_seed, session_id, workspace_dir, usage, raw_output, wall_ms) VALUES (${sqlLit(tk)}, ${String(n)}, ${String(t)}, ${jsonb(rouges)}, ${sqlLit(sha(`${sid}-commit`))}, ${jsonb(s.tokens)}, ${sqlLit(`t86-qa-seed-${String(r)}-${String(n)}`)}, ${sqlLit(sid)}, '/tmp/t95-espace', '{}'::jsonb, '', 1000);`,
      );
    });
    const ctl = campagne === CAMPAGNE ? CONTROLE[cle(b, r, n)] : undefined;
    const targeted: Record<string, { score: number }> = {};
    for (const c of CIBLEES[n] as string[]) targeted[c] = { score: ctl?.zero.includes(c) === true ? 0 : 1 };
    const dernier = `${campagne}-${b}-r${String(r)}-p${String(n)}-t${String(ks.length - 1)}`;
    sql.push(
      `INSERT INTO bench_f_platform_pilot_periods(trajectory_key, period_index, period_key, configuration_id, arm, repetition, seed, commit_sha, workspace_dir, targeted, differential, regressions, tokens, turns, duration_ms, cost_usd, code_quality) VALUES (${sqlLit(tk)}, ${String(n)}, ${sqlLit(`P${nn(n)}`)}, ${sqlLit(`cfg-t95-${b}`)}, ${sqlLit(b)}, ${String(r)}, ${sqlLit(`t76-seed-${String(r)}-${String(n)}`)}, ${sqlLit(sha(`${dernier}-commit`))}, '/tmp/t95-espace', ${jsonb(targeted)}, '{}'::jsonb, ${jsonb(ctl?.regressions ?? [])}, ${jsonb(tokensPeriode)}, ${String(ks.length)}, 60000, 1.5, '{}'::jsonb);`,
    );
    sql.push(`INSERT INTO bench_pilot_conduct_periods(campaign_id, trajectory_key, period_index, model_call_ids) VALUES (${sqlLit(campagne)}, ${sqlLit(tk)}, ${String(n)}, '[]'::jsonb);`);
  }
  return sql;
}

type Ligne = Json;
function lignes(db: string, sql: string): Ligne[] {
  const r = psql(db, sql);
  if (!r.ok || r.out === '') return [];
  return r.out
    .split('\n')
    .filter((l) => l.trim() !== '')
    .map((l) => JSON.parse(l) as Ligne);
}

type Scenario = {
  db: string;
  seau: string;
  peuplement: { ok: boolean; out: string };
  s3Sonde: string | null;
  sourceClauses: Map<string, number>;
  appel: AppelCli;
  artefacts: { json: unknown; texte: string | null; erreur: string | null };
  comptes: { tours: number; notees: number; couts: number; hook: number; sessionsIncoherentes: string[] };
};

let SCENARIO: Promise<Scenario> | null = null;
function scenario(): Promise<Scenario> {
  if (SCENARIO === null) SCENARIO = construireScenario();
  return SCENARIO;
}

async function construireScenario(): Promise<Scenario> {
  const db = creerBase('net');
  const seau = `bench-${RUN}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);
  const sql: string[] = [SCHEMAS];
  for (const b of BRAS) for (const r of REPETITIONS) sql.push(...sqlDeTrajectoire(CAMPAGNE, b, r, (n) => kDesTours(b, r, n)));
  sql.push(...sqlDeTrajectoire(LEURRE, 'T', 1, () => [K_LEURRE]));
  const dir = repertoireJetable('sql');
  const fichier = path.join(dir, 'campagne.sql');
  fs.writeFileSync(fichier, `BEGIN;\n${sql.join('\n')}\nCOMMIT;\n`);
  const peuplement = psqlFichier(db, fichier);

  // Sonde du stockage objet REEL (prerequis declare de T95).
  let s3Sonde: string | null = null;
  try {
    const { S, h } = await magasin(seau, `sonde-${RUN}`);
    const m = await S.putArtifact(h, Buffer.from('t95-sonde', 'utf8'));
    const b = Buffer.from(await S.getArtifact(h, m.ref)).toString('utf8');
    if (b !== 't95-sonde') s3Sonde = `relu ${JSON.stringify(b)}`;
  } catch (e) {
    s3Sonde = e instanceof Error ? e.message : String(e);
  }

  // Source de clauses (entree en vigueur), comme T87/T88.
  const sourceClauses = new Map<string, number>();
  try {
    const mod = (await import(pathToFileURL(path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference', 'f-platform-clauses.mjs')).href)) as {
      PLATFORM_CLAUSES?: { id: string; enters: unknown }[];
    };
    for (const c of mod.PLATFORM_CLAUSES ?? []) {
      const m = /^P?(\d{1,2})$/i.exec(String(c.enters).trim());
      if (m !== null) sourceClauses.set(c.id, Number(m[1]));
    }
  } catch {
    /* PRECONDITION la nommera */
  }

  // Coherence des lignes fabriquees : tokens.total d'un tour = Σ de ses lignes de cout.
  const incoherentes = lignes(
    db,
    `SELECT row_to_json(x) FROM (SELECT t.session_id, (t.tokens->>'total')::bigint AS total,
       (SELECT COALESCE(SUM(c.input_tokens + c.direct_output_tokens + c.direct_cache_creation_tokens + c.persistence_cache_read_tokens), 0)
          FROM bench_token_ledger_costs c WHERE c.session_id = t.session_id) AS ventile
       FROM bench_qa_gate_turns t) x WHERE x.total <> x.ventile`,
  ).map((l) => rendu(l));
  const compte = (q: string): number => Number(psql(db, q).out || 'NaN');
  const comptes = {
    tours: compte('SELECT COUNT(*) FROM bench_qa_gate_turns'),
    notees: compte('SELECT COUNT(*) FROM bench_f_platform_pilot_periods'),
    couts: compte('SELECT COUNT(*) FROM bench_token_ledger_costs'),
    hook: compte('SELECT COUNT(*) FROM bench_test_hook_calls'),
    sessionsIncoherentes: incoherentes,
  };

  const env: NodeJS.ProcessEnv = { ...process.env };
  const appel = await lancer('net-analysis', ['--campaign-id', CAMPAGNE, '--postgres-database', db, '--s3-bucket', seau], env);

  // Les artefacts du stockage objet.
  const artefacts: Scenario['artefacts'] = { json: undefined, texte: null, erreur: null };
  const refs = estObjet(appel.resultat?.artifacts) ? (appel.resultat?.artifacts as Json) : null;
  if (refs !== null && typeof refs.json === 'string' && typeof refs.text === 'string') {
    try {
      const { S, h } = await magasin(seau, CAMPAGNE);
      artefacts.json = JSON.parse(Buffer.from(await S.getArtifact(h, refs.json)).toString('utf8')) as unknown;
      artefacts.texte = Buffer.from(await S.getArtifact(h, refs.text)).toString('utf8');
    } catch (e) {
      artefacts.erreur = e instanceof Error ? e.message : String(e);
    }
  } else artefacts.erreur = `artifacts = ${rendu(appel.resultat?.artifacts)}`;

  return { db, seau, peuplement, s3Sonde, sourceClauses, appel, artefacts, comptes };
}

/* ═══════════════════════════════ II.7 : seconde base, la campagne C avec un bras O */

const INCONNU = `t95-inconnu-${RUN}`;

type ScenarioO = {
  peuplement: { ok: boolean; out: string };
  comptes: { tours: number; notees: number; sessionsIncoherentes: string[] };
  appel: AppelCli;
  inconnu: AppelCli;
  artefacts: { json: unknown; texte: string | null; erreur: string | null };
};

let SCENARIO_O: Promise<ScenarioO> | null = null;
function scenarioO(): Promise<ScenarioO> {
  if (SCENARIO_O === null) SCENARIO_O = construireScenarioO();
  return SCENARIO_O;
}

async function construireScenarioO(): Promise<ScenarioO> {
  const db = creerBase('neto');
  const seau = `bench-${RUN}-o`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);
  const sql: string[] = [SCHEMAS];
  // La MEME campagne C (memes cles) que la premiere base, plus le bras O.
  for (const b of BRAS) for (const r of REPETITIONS) sql.push(...sqlDeTrajectoire(CAMPAGNE, b, r, (n) => kDesTours(b, r, n)));
  for (const r of REPETITIONS) sql.push(...sqlDeTrajectoire(CAMPAGNE, 'O', r, (n) => kDesToursO(r, n), { profil: 'T', grandLivre: grandLivreO(MODELE_OPUS) }));
  sql.push(...sqlDeTrajectoire(LEURRE, 'T', 1, () => [K_LEURRE]));
  sql.push(...sqlDeTrajectoire(INCONNU, 'O', 1, (n) => [K_O[1][n - 1] as number], { profil: 'T', grandLivre: grandLivreO(MODELE_INCONNU) }));
  const dir = repertoireJetable('sql-o');
  const fichier = path.join(dir, 'campagne-o.sql');
  fs.writeFileSync(fichier, `BEGIN;\n${sql.join('\n')}\nCOMMIT;\n`);
  const peuplement = psqlFichier(db, fichier);

  const incoherentes = lignes(
    db,
    `SELECT row_to_json(x) FROM (SELECT t.session_id, (t.tokens->>'total')::bigint AS total,
       (SELECT COALESCE(SUM(c.input_tokens + c.direct_output_tokens + c.direct_cache_creation_tokens + c.persistence_cache_read_tokens), 0)
          FROM bench_token_ledger_costs c WHERE c.session_id = t.session_id) AS ventile,
       (SELECT COALESCE(SUM(g.input_tokens + g.output_tokens + g.cache_creation_tokens + g.cache_read_tokens), 0)
          FROM bench_token_ledger g WHERE g.session_id = t.session_id) AS grand_livre
       FROM bench_qa_gate_turns t) x WHERE x.total <> x.ventile OR x.total <> x.grand_livre`,
  ).map((l) => rendu(l));
  const compte = (q: string): number => Number(psql(db, q).out || 'NaN');
  const comptes = {
    tours: compte('SELECT COUNT(*) FROM bench_qa_gate_turns'),
    notees: compte('SELECT COUNT(*) FROM bench_f_platform_pilot_periods'),
    sessionsIncoherentes: incoherentes,
  };

  const env: NodeJS.ProcessEnv = { ...process.env };
  const appel = await lancer('net-analysis', ['--campaign-id', CAMPAGNE, '--postgres-database', db, '--s3-bucket', seau], env);
  const inconnu = await lancer('net-analysis', ['--campaign-id', INCONNU, '--postgres-database', db, '--s3-bucket', seau], env);

  const artefacts: ScenarioO['artefacts'] = { json: undefined, texte: null, erreur: null };
  const refs = estObjet(appel.resultat?.artifacts) ? (appel.resultat?.artifacts as Json) : null;
  if (refs !== null && typeof refs.json === 'string' && typeof refs.text === 'string') {
    try {
      const { S, h } = await magasin(seau, CAMPAGNE);
      artefacts.json = JSON.parse(Buffer.from(await S.getArtifact(h, refs.json)).toString('utf8')) as unknown;
      artefacts.texte = Buffer.from(await S.getArtifact(h, refs.text)).toString('utf8');
    } catch (e) {
      artefacts.erreur = e instanceof Error ? e.message : String(e);
    }
  } else artefacts.erreur = `artifacts = ${rendu(appel.resultat?.artifacts)}`;

  return { peuplement, comptes, appel, inconnu, artefacts };
}

function exigePreconditionsO(o: ScenarioO): void {
  exige(o.peuplement.ok, 'campagne-a-quatre-bras-fabriquee-en-base', `PRECONDITION peuplement (O) : ${court(o.peuplement.out, 800)}`);
  // 4 bras x 4 rep x 3 periodes + leurre 3 + inconnu 3 ; tours = 48 + 9 corrections + 3 + 3.
  exige(
    o.comptes.notees === 54 && o.comptes.tours === 63 && o.comptes.sessionsIncoherentes.length === 0,
    'lignes-fabriquees-a-quatre-bras-coherentes',
    `PRECONDITION lignes (O) : ${rendu(o.comptes)}`,
  );
  // L'oracle direct du prix et des jetons de O retombe sur les valeurs ecrites a la main (IV.bis).
  const defauts: string[] = [];
  for (const b of BRAS4) {
    for (const r of REPETITIONS) {
      const p = prixAttendu(b, r);
      if (!proche(p, ATTENDU_PRIX[b][r], 1e-12)) defauts.push(`prix ${b} rep ${String(r)} : oracle ${String(p)}, ecrit ${String(ATTENDU_PRIX[b][r])}`);
    }
  }
  for (const r of REPETITIONS) {
    const tok = somme(PERIODES.map((n) => somme(kDesToursO(r, n).map((k, t) => k * (t === 0 ? S_PROFIL.T : S_CORRECTION.T)))));
    if (tok !== ATTENDU_COUTS_O[r]) defauts.push(`jetons O rep ${String(r)} : oracle ${String(tok)}, ecrit ${String(ATTENDU_COUTS_O[r])}`);
  }
  if (somme(REPETITIONS.map((r) => ATTENDU_COUTS_O[r])) !== ATTENDU_TOTAL_O) defauts.push('total O');
  const v = REPETITIONS.map((r) => Math.log(ATTENDU_PRIX.O[r] / ATTENDU_PRIX.T[r]));
  if (!v.every((x, i) => proche(x, ATTENDU_H3.valeurs[i] as number, 1e-12))) defauts.push(`valeurs de H3 : ${rendu(v)}`);
  exige(defauts.length === 0, 'oracle-du-prix-conforme-au-calcul-a-la-main', `PRECONDITION oracle (O) : ${defauts.join(' ; ')}`);
}

/** H3 recu contre l'attendu : memes controles que H1/H2, repetitions donnees. */
function defautsH3(et: string, h: unknown, a: AttenduH, reps: readonly number[]): string[] {
  if (!estObjet(h)) return [`${et} absent (recu ${rendu(h)})`];
  const d: string[] = [];
  reps.forEach((r, i) => {
    const v = parRepetition(h.values, r);
    if (!proche(v?.value, a.valeurs[i] as number, 1e-9)) d.push(`${et}.values rep ${String(r)} = ${rendu(v?.value)}, attendu ${String(a.valeurs[i])} (ln du rapport des PRIX, apparie)`);
  });
  if (liste(h.values).length !== reps.length) d.push(`${et}.values : ${String(liste(h.values).length)} repetition(s), attendu ${String(reps.length)}`);
  if (!egalEntier(h.n, reps.length)) d.push(`${et}.n = ${rendu(h.n)}, attendu ${String(reps.length)}`);
  if (!proche(h.mean, a.mean, 1e-9)) d.push(`${et}.mean = ${rendu(h.mean)}, attendu ${String(a.mean)}`);
  if (!proche(h.sd, a.sd, 1e-8)) d.push(`${et}.sd = ${rendu(h.sd)}, attendu ${String(a.sd)}`);
  if (!proche(h.t, a.t, 1e-8)) d.push(`${et}.t = ${rendu(h.t)}, attendu ${String(a.t)}`);
  if (!proche(h.df, a.df, 1e-12)) d.push(`${et}.df = ${rendu(h.df)}, attendu ${String(a.df)}`);
  if (!procheP(h.p, a.p)) d.push(`${et}.p = ${rendu(h.p)}, attendu ${String(a.p)}`);
  if (!procheP(h.p_holm, a.p_holm)) d.push(`${et}.p_holm = ${rendu(h.p_holm)}, attendu ${String(a.p_holm)} (famille propre : p_holm = p)`);
  const ic = Array.isArray(h.ci95) ? h.ci95 : [];
  if (!(proche(ic[0], a.ic95[0], 1e-6) && proche(ic[1], a.ic95[1], 1e-6))) d.push(`${et}.ci95 = ${rendu(h.ci95)}, attendu ${rendu(a.ic95)}`);
  if (h.reject !== a.reject) d.push(`${et}.reject = ${rendu(h.reject)}, attendu ${String(a.reject)}`);
  return d;
}

/* ═══════════════════════════════════════════════════ preconditions communes */

function exigePreconditions(s: Scenario): void {
  exige(s.peuplement.ok, 'campagne-fabriquee-en-base', `PRECONDITION peuplement : ${court(s.peuplement.out, 800)}`);
  exige(s.s3Sonde === null, 'stockage-objet-reel-joignable', `PRECONDITION stockage objet : ${String(s.s3Sonde)}`);
  // Tables : 3 bras x 4 rep x 3 periodes (+ 3 du leurre) ; tours = 36 + 8 corrections + 3.
  exige(
    s.comptes.notees === 39 && s.comptes.tours === 47 && s.comptes.sessionsIncoherentes.length === 0 && s.comptes.hook > 0,
    'lignes-fabriquees-coherentes',
    `PRECONDITION lignes : ${rendu(s.comptes)}`,
  );
  // Entree en vigueur des clauses citees = la source de clauses.
  const ecarts = Object.entries(ENTREE_ATTENDUE).filter(([c, e]) => s.sourceClauses.get(c) !== e);
  exige(ecarts.length === 0, 'entrees-des-clauses-conformes-a-la-source', `PRECONDITION source de clauses : ${rendu(ecarts.map(([c, e]) => [c, e, s.sourceClauses.get(c)]))}`);
  // L'oracle direct retombe sur les valeurs ecrites a la main.
  const defauts: string[] = [];
  for (const b of BRAS) {
    if (sommeQuad(Object.values(PROFIL[b]).reduce((a, q) => [a[0] + q[0], a[1] + q[1], a[2] + q[2], a[3] + q[3]] as Quad, ZERO)) !== S_PROFIL[b]) defauts.push(`profil ${b}`);
    for (const r of REPETITIONS) {
      const c = somme(PERIODES.map((n) => repAttendue(b, r, n).tokens));
      if (c !== ATTENDU_COUTS[b][r]) defauts.push(`cout ${b} rep ${String(r)} : oracle ${String(c)}, ecrit ${String(ATTENDU_COUTS[b][r])}`);
    }
    const v = ventilationAttendue(b, null);
    for (const c of CATEGORIES) if (rendu(v[c]) !== rendu(ATTENDU_VENTILATION[b][c] ?? ZERO)) defauts.push(`ventilation ${b} ${c}`);
    if (totalVentilation(v) !== ATTENDU_TOTAL[b]) defauts.push(`total ${b}`);
    PERIODES.forEach((n, i) => {
      if (totalVentilation(ventilationAttendue(b, n)) !== ATTENDU_COUT_PERIODE[b][i]) defauts.push(`periode ${b} P${String(n)}`);
    });
  }
  // II.6 : profils de genres et de cibles coherents avec PROFIL / CORRECTION ; oracle = valeurs ecrites.
  for (const b of BRAS) {
    const ba = GENRES.reduce((a, g) => plusQuad(a, GENRES_PROFIL[b][g]), ZERO);
    if (rendu(ba) !== rendu(quadDe(PROFIL[b], 'Bash:autre'))) defauts.push(`genres du profil ${b} != Bash:autre`);
    const couples: [Partial<Record<Categorie, Quad>>, Repartition, Record<Genre, Quad> | null][] = [
      [PROFIL[b], CIBLES_PROFIL[b], GENRES_PROFIL[b]],
      [CORRECTION[b], CIBLES_CORRECTION, null],
    ];
    for (const [prof, repart, gen] of couples) {
      for (const sc of PORTEES) {
        const sumC = CIBLES.reduce((a, c) => plusQuad(a, repart[sc]?.[c] ?? ZERO), ZERO);
        const ref = sc === 'lecture' || sc === 'ecriture' ? (gen === null ? ZERO : gen[sc]) : quadDe(prof, sc);
        if (rendu(sumC) !== rendu(ref)) defauts.push(`cibles ${b} ${sc} != ${rendu(ref)}`);
      }
    }
    const ga = genresAttendus(b, null);
    for (const g of GENRES) if (rendu(ga[g]) !== rendu(ATTENDU_GENRES[b][g])) defauts.push(`genres ${b} ${g} : oracle ${rendu(ga[g])}`);
  }
  for (const c of CIBLES) if (rendu(ciblesAttendues('T', null).Read[c]) !== rendu(ATTENDU_READ_T[c] ?? ZERO)) defauts.push(`Read T ${c}`);
  const lnH = (num: Bras, den: Bras): number[] => REPETITIONS.map((r) => Math.log(ATTENDU_COUTS[num][r] / ATTENDU_COUTS[den][r]));
  if (!lnH('M', 'T').every((x, i) => proche(x, ATTENDU_H1.valeurs[i] as number, 1e-12))) defauts.push('valeurs de H1');
  if (!lnH('H', 'M').every((x, i) => proche(x, ATTENDU_H2.valeurs[i] as number, 1e-12))) defauts.push('valeurs de H2');
  exige(defauts.length === 0, 'oracle-conforme-au-calcul-a-la-main', `PRECONDITION oracle : ${defauts.join(' ; ')}`);
}

/* ═══════════════════════════════════════════════════════ lecture du rapport */

function analyse(s: Scenario): Json | null {
  const r = s.appel.resultat;
  return r !== null && estObjet(r.net_analysis) ? r.net_analysis : null;
}
const liste = (v: unknown): Json[] => (Array.isArray(v) ? v.filter(estObjet) : []);
const parRepetition = (v: unknown, r: number): Json | undefined => liste(v).find((e) => e.repetition === r);
function indexDePeriode(v: unknown): number | null {
  if (typeof v === 'number' && Number.isInteger(v)) return v;
  if (typeof v === 'string') {
    const m = /^P?(\d{1,2})$/i.exec(v.trim());
    if (m !== null) return Number(m[1]);
  }
  return null;
}
const parPeriode = (v: unknown, n: number): Json | undefined => liste(v).find((e) => indexDePeriode(e.period) === n);
const idsTries = (v: unknown): string[] | null => (Array.isArray(v) ? v.map((x) => String(x)).sort() : null);

function defautsStat(et: string, recu: unknown, attendu: Stat, tol = 1e-9): string[] {
  if (!estObjet(recu)) return [`${et} absent (recu ${rendu(recu)}, attendu ${rendu(attendu)})`];
  const d: string[] = [];
  for (const k of ['mean', 'min', 'max'] as const) {
    if (!proche(recu[k], attendu[k], tol)) d.push(`${et}.${k} = ${rendu(recu[k])}, attendu ${String(attendu[k])}`);
  }
  return d;
}

function defautsH(et: string, h: unknown, a: AttenduH): string[] {
  if (!estObjet(h)) return [`${et} absent (recu ${rendu(h)})`];
  const d: string[] = [];
  REPETITIONS.forEach((r, i) => {
    const v = parRepetition(h.values, r);
    if (!proche(v?.value, a.valeurs[i] as number, 1e-9)) d.push(`${et}.values rep ${String(r)} = ${rendu(v?.value)}, attendu ${String(a.valeurs[i])} (apparie : meme repetition)`);
  });
  if (!egalEntier(h.n, 4)) d.push(`${et}.n = ${rendu(h.n)}, attendu 4`);
  if (!proche(h.mean, a.mean, 1e-9)) d.push(`${et}.mean = ${rendu(h.mean)}, attendu ${String(a.mean)}`);
  if (!proche(h.sd, a.sd, 1e-8)) d.push(`${et}.sd = ${rendu(h.sd)}, attendu ${String(a.sd)}`);
  if (!proche(h.t, a.t, 1e-8)) d.push(`${et}.t = ${rendu(h.t)}, attendu ${String(a.t)}`);
  if (!proche(h.df, a.df, 1e-12)) d.push(`${et}.df = ${rendu(h.df)}, attendu ${String(a.df)}`);
  if (!procheP(h.p, a.p)) d.push(`${et}.p = ${rendu(h.p)}, attendu ${String(a.p)}`);
  if (!procheP(h.p_holm, a.p_holm)) d.push(`${et}.p_holm = ${rendu(h.p_holm)}, attendu ${String(a.p_holm)} (Holm sur deux hypotheses)`);
  const ic = Array.isArray(h.ci95) ? h.ci95 : [];
  if (!(proche(ic[0], a.ic95[0], 1e-6) && proche(ic[1], a.ic95[1], 1e-6))) d.push(`${et}.ci95 = ${rendu(h.ci95)}, attendu ${rendu(a.ic95)} (t de Student a n−1 ddl)`);
  if (h.reject !== a.reject) d.push(`${et}.reject = ${rendu(h.reject)}, attendu ${String(a.reject)}`);
  return d;
}

const COMPOSANTES = ['input', 'direct_output', 'direct_cache_creation', 'direct', 'persistence', 'total'] as const;
function composantesDe(q: Quad): Record<(typeof COMPOSANTES)[number], number> {
  return { input: q[0], direct_output: q[1], direct_cache_creation: q[2], direct: q[1] + q[2], persistence: q[3], total: sommeQuad(q) };
}
function defautsVentilation(et: string, recu: unknown, attendu: Record<Categorie, Quad>, coutDuPerimetre: number): string[] {
  if (!estObjet(recu)) return [`${et} absente (recu ${rendu(recu)})`];
  const d: string[] = [];
  const total = totalVentilation(attendu);
  if (total !== coutDuPerimetre) d.push(`ORACLE ${et} : ${String(total)} != ${String(coutDuPerimetre)}`);
  if (!egalEntier(recu.total, total)) d.push(`${et}.total = ${rendu(recu.total)}, attendu ${String(total)} (= cout du perimetre)`);
  const cats = estObjet(recu.categories) ? recu.categories : {};
  let sommeRecue = 0;
  for (const c of CATEGORIES) {
    const e = cats[c];
    if (!estObjet(e)) {
      d.push(`${et}.categories["${c}"] absente (onze categories toujours presentes)`);
      continue;
    }
    const a = composantesDe(attendu[c]);
    for (const k of COMPOSANTES) {
      if (!egalEntier(e[k], a[k])) d.push(`${et}.categories["${c}"].${k} = ${rendu(e[k])}, attendu ${String(a[k])}`);
    }
    if (!proche(e.share, a.total / total, 1e-9)) d.push(`${et}.categories["${c}"].share = ${rendu(e.share)}, attendu ${String(a.total / total)}`);
    sommeRecue += typeof e.total === 'number' ? e.total : Number(e.total);
  }
  if (sommeRecue !== coutDuPerimetre) d.push(`${et} : somme des categories ${String(sommeRecue)} != cout ${String(coutDuPerimetre)}`);
  return d;
}

/** II.6 : bash_autre_breakdown recu contre l'attendu ; total = Bash:autre de breakdown. */
function defautsGenres(et: string, recu: unknown, attendu: Record<Genre, Quad>, bashAutre: Quad): string[] {
  if (!estObjet(recu)) return [`${et} absente (recu ${rendu(recu)}) — Bash:autre par genre (II.6)`];
  const d: string[] = [];
  const total = sommeQuad(bashAutre);
  if (!egalEntier(recu.total, total)) d.push(`${et}.total = ${rendu(recu.total)}, attendu ${String(total)} (= Bash:autre)`);
  const gs = estObjet(recu.genres) ? recu.genres : {};
  let sommeRecue = 0;
  for (const g of GENRES) {
    const e = gs[g];
    if (!estObjet(e)) {
      d.push(`${et}.genres["${g}"] absent (quatre genres toujours presents)`);
      continue;
    }
    const a = composantesDe(attendu[g]);
    for (const k of COMPOSANTES) if (!egalEntier(e[k], a[k])) d.push(`${et}.genres["${g}"].${k} = ${rendu(e[k])}, attendu ${String(a[k])}`);
    if (!proche(e.share, total > 0 ? a.total / total : 0, 1e-9)) d.push(`${et}.genres["${g}"].share = ${rendu(e.share)}, attendu ${String(total > 0 ? a.total / total : 0)}`);
    sommeRecue += Number(e.total);
  }
  if (sommeRecue !== total) d.push(`${et} : somme des genres ${String(sommeRecue)} != Bash:autre ${String(total)}`);
  return d;
}
/** II.6 : target_breakdown recu contre l'attendu ; total d'une portee = categorie ou genre. */
function defautsCibles(et: string, recu: unknown, attendu: Record<Portee, Record<Cible, Quad>>, ventilation: Record<Categorie, Quad>, genres: Record<Genre, Quad>): string[] {
  if (!estObjet(recu)) return [`${et} absente (recu ${rendu(recu)}) — repartition par cible (II.6)`];
  const d: string[] = [];
  const scopes = estObjet(recu.scopes) ? recu.scopes : {};
  for (const sc of PORTEES) {
    const e = scopes[sc];
    if (!estObjet(e)) {
      d.push(`${et}.scopes["${sc}"] absente (sept portees toujours presentes)`);
      continue;
    }
    const estGenre = sc === 'lecture' || sc === 'ecriture';
    const ref = sommeQuad(estGenre ? genres[sc] : ventilation[sc]);
    const total = somme(CIBLES.map((c) => sommeQuad(attendu[sc][c])));
    if (total !== ref) d.push(`ORACLE ${et} ${sc} : ${String(total)} != ${String(ref)}`);
    if (!egalEntier(e.total, ref)) d.push(`${et}.scopes["${sc}"].total = ${rendu(e.total)}, attendu ${String(ref)} (= ${estGenre ? 'genre' : 'categorie'})`);
    const ts = estObjet(e.targets) ? e.targets : {};
    let sommeRecue = 0;
    for (const c of CIBLES) {
      const x = ts[c];
      if (!estObjet(x)) {
        d.push(`${et}.scopes["${sc}"].targets["${c}"] absente (quatre cibles toujours presentes)`);
        continue;
      }
      const a = composantesDe(attendu[sc][c]);
      for (const k of COMPOSANTES) if (!egalEntier(x[k], a[k])) d.push(`${et}.scopes["${sc}"].targets["${c}"].${k} = ${rendu(x[k])}, attendu ${String(a[k])}`);
      if (!proche(x.share, ref > 0 ? a.total / ref : 0, 1e-9)) d.push(`${et}.scopes["${sc}"].targets["${c}"].share = ${rendu(x.share)}, attendu ${String(ref > 0 ? a.total / ref : 0)}`);
      sommeRecue += Number(x.total);
    }
    if (sommeRecue !== ref) d.push(`${et}.scopes["${sc}"] : somme des cibles ${String(sommeRecue)} != ${String(ref)}`);
  }
  return d;
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T95 — le rapport de l experience a trois bras et la ventilation des jetons', () => {
  test(
    'T95.A1 — sur des donnees fabriquees aux effets connus, H1 = ln(M/T) et H2 = ln(H/M) apparies par repetition, leurs IC a 95 %, les p bruts et de Holm et les decisions sont ceux calcules a la main',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      // Discrimination (IV) : Bonferroni ne rejetterait pas H1, Holm la rejette ; sans correction, p_holm(H2) changerait.
      exige(
        Math.min(1, 2 * ATTENDU_H1.p) >= ALPHA && ATTENDU_H1.p_holm < ALPHA && ATTENDU_H2.p_holm !== ATTENDU_H2.p,
        'holm-bonferroni-et-sans-correction-se-distinguent',
        `DONNEES-NON-DISCRIMINANTES : ${rendu([ATTENDU_H1.p, ATTENDU_H2.p])}`,
      );
      const defauts: string[] = [];
      const na = analyse(s);
      if (na === null) defauts.push(`aucun rapport net_analysis (${messageEchec('bench net-analysis', s.appel)})`);
      else {
        if (s.appel.exit !== 0) defauts.push(`bench net-analysis : sortie ${String(s.appel.exit)}, attendu 0`);
        if (s.appel.resultat?.schema !== 'bench.net_analysis.result/1') defauts.push(`schema = ${rendu(s.appel.resultat?.schema)}`);
        if (s.appel.resultat?.campaign_id !== CAMPAGNE) defauts.push(`campaign_id = ${rendu(s.appel.resultat?.campaign_id)}`);
        if (!proche(na.alpha, ALPHA, 1e-12)) defauts.push(`alpha = ${rendu(na.alpha)}, attendu 0.05`);
        if (rendu((Array.isArray(na.periods) ? na.periods : []).map(indexDePeriode)) !== rendu([...PERIODES])) defauts.push(`periods = ${rendu(na.periods)}, attendu [1,2,3]`);
        const couts = estObjet(na.costs) ? na.costs : {};
        for (const b of BRAS) {
          for (const r of REPETITIONS) {
            const e = parRepetition(couts[b], r);
            if (!egalEntier(e?.tokens, ATTENDU_COUTS[b][r])) defauts.push(`costs.${b} rep ${String(r)}.tokens = ${rendu(e?.tokens)}, attendu ${String(ATTENDU_COUTS[b][r])} (tous les tours, P1–P3, campagne seule)`);
            if (e !== undefined && e.trajectory_key !== cleDeTrajectoire(CAMPAGNE, b, r)) defauts.push(`costs.${b} rep ${String(r)}.trajectory_key = ${rendu(e.trajectory_key)}`);
          }
          if (liste(couts[b]).length !== REPETITIONS.length) defauts.push(`costs.${b} : ${String(liste(couts[b]).length)} trajectoire(s), attendu 4 (aucune d une autre campagne)`);
        }
        defauts.push(...defautsH('H1', na.H1, ATTENDU_H1), ...defautsH('H2', na.H2, ATTENDU_H2));
      }
      aucunDefaut(defauts, 'H1-H2-holm-conformes');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T95.A2 — la ventilation par bras, par periode et par categorie, en cout direct et en cout de persistance, est celle calculee a la main, et sa somme est egale au cout total de chaque bras',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      const na = analyse(s);
      if (na === null) defauts.push(`aucun rapport net_analysis (${messageEchec('bench net-analysis', s.appel)})`);
      else {
        if (rendu(na.categories) !== rendu([...CATEGORIES])) defauts.push(`categories = ${rendu(na.categories)}, attendu ${rendu(CATEGORIES)}`);
        const parBras = estObjet(na.by_arm) ? na.by_arm : {};
        for (const b of BRAS) {
          const a = parBras[b];
          if (!estObjet(a)) {
            defauts.push(`by_arm.${b} absent`);
            continue;
          }
          if (!egalEntier(a.total_cost, ATTENDU_TOTAL[b])) defauts.push(`by_arm.${b}.total_cost = ${rendu(a.total_cost)}, attendu ${String(ATTENDU_TOTAL[b])}`);
          const vb: Record<Categorie, Quad> = {} as Record<Categorie, Quad>;
          for (const c of CATEGORIES) vb[c] = ATTENDU_VENTILATION[b][c] ?? ZERO;
          defauts.push(...defautsVentilation(`by_arm.${b}.breakdown`, a.breakdown, vb, ATTENDU_TOTAL[b]));
          // II.6 : Bash:autre par genre (calcule a la main) et repartition par cible (oracle direct).
          defauts.push(...defautsGenres(`by_arm.${b}.bash_autre_breakdown`, a.bash_autre_breakdown, ATTENDU_GENRES[b], vb['Bash:autre']));
          defauts.push(...defautsCibles(`by_arm.${b}.target_breakdown`, a.target_breakdown, ciblesAttendues(b, null), vb, ATTENDU_GENRES[b]));
          PERIODES.forEach((n, i) => {
            const p = parPeriode(a.periods, n);
            if (p === undefined) {
              defauts.push(`by_arm.${b}.periods P${String(n)} absente`);
              return;
            }
            defauts.push(...defautsVentilation(`by_arm.${b}.periods[P${String(n)}].breakdown`, p.breakdown, ventilationAttendue(b, n), ATTENDU_COUT_PERIODE[b][i] as number));
            const vn = ventilationAttendue(b, n);
            const gn = genresAttendus(b, n);
            defauts.push(...defautsGenres(`by_arm.${b}.periods[P${String(n)}].bash_autre_breakdown`, p.bash_autre_breakdown, gn, vn['Bash:autre']));
            defauts.push(...defautsCibles(`by_arm.${b}.periods[P${String(n)}].target_breakdown`, p.target_breakdown, ciblesAttendues(b, n), vn, gn));
          });
        }
        // Part de Bash:tests dans M contre celle du hook dans H (critere secondaire).
        const ts = estObjet(na.test_share) ? na.test_share : null;
        if (ts === null) defauts.push('test_share absent');
        else {
          for (const b of ['M', 'H'] as const) {
            const e = estObjet(ts[b]) ? (ts[b] as Json) : {};
            const a = ATTENDU_PART_TESTS[b];
            if (!egalEntier(e.tokens, a.tokens) || !egalEntier(e.total, a.total) || !proche(e.share, a.share, 1e-9)) defauts.push(`test_share.${b} = ${rendu(ts[b])}, attendu ${rendu(a)}`);
          }
          if (!proche(ts.difference, ATTENDU_PART_TESTS.H.share - ATTENDU_PART_TESTS.M.share, 1e-9)) defauts.push(`test_share.difference = ${rendu(ts.difference)}`);
          for (const n of PERIODES) {
            const p = parPeriode(ts.periods, n);
            for (const b of ['M', 'H'] as const) {
              const v = ventilationAttendue(b, n);
              const tok = sommeQuad(v['Bash:tests']);
              const tot = totalVentilation(v);
              const e = p !== undefined && estObjet(p[b]) ? (p[b] as Json) : {};
              if (!egalEntier(e.tokens, tok) || !egalEntier(e.total, tot) || !proche(e.share, tok / tot, 1e-9)) defauts.push(`test_share.periods P${String(n)}.${b} = ${rendu(e)}, attendu ${rendu({ tokens: tok, total: tot, share: tok / tot })}`);
            }
          }
        }
      }
      aucunDefaut(defauts, 'ventilation-conforme');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T95.A3 — par bras et par periode : cout de livraison verte, part des corrections, tours, rouges dont regressions, note de controle, appels interceptes par le hook et commandes chainees perdues, sous-agents ; artefacts JSON et texte dans le stockage objet',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      const na = analyse(s);
      if (na === null) defauts.push(`aucun rapport net_analysis (${messageEchec('bench net-analysis', s.appel)})`);
      else {
        const parBras = estObjet(na.by_arm) ? na.by_arm : {};
        for (const b of BRAS) {
          const a = parBras[b];
          const ps = estObjet(a) ? liste(a.periods) : [];
          if (rendu(ps.map((p) => indexDePeriode(p.period))) !== rendu([...PERIODES])) defauts.push(`by_arm.${b}.periods = ${rendu(ps.map((p) => p.period))}, attendu [1,2,3] dans l ordre`);
          for (const n of PERIODES) {
            const p = parPeriode(estObjet(a) ? a.periods : undefined, n);
            const et = `by_arm.${b}.periods[P${String(n)}]`;
            if (p === undefined) {
              defauts.push(`${et} absente`);
              continue;
            }
            const reps = REPETITIONS.map((r) => repAttendue(b, r, n));
            const st = (f: (x: RepAttendue) => number): Stat => statDe(reps.map(f));
            const mesures: [string, Stat][] = [
              ['cost', st((x) => x.tokens)],
              ['correction_share', st((x) => x.correction_share)],
              ['turns', st((x) => x.turns)],
              ['red_at_turn0', st((x) => x.red_at_turn0.length)],
              ['regressions_at_turn0', st((x) => x.regressions_at_turn0.length)],
              ['control_satisfied', st((x) => x.control.satisfied)],
              ['control_regressions', st((x) => x.control.regressions.length)],
              ['hook_intercepted', st((x) => x.hook.intercepted)],
              ['hook_chained_lost', st((x) => x.hook.chained_lost)],
              ['subagent_explore', st((x) => x.subagents.explore)],
              ['subagent_other', st((x) => x.subagents.other)],
            ];
            for (const [m, att] of mesures) defauts.push(...defautsStat(`${et}.${m}`, p[m], att));
            for (const x of reps) {
              const e = parRepetition(p.repetitions, x.repetition);
              const er = `${et} rep ${String(x.repetition)}`;
              if (e === undefined) {
                defauts.push(`${er} absente`);
                continue;
              }
              if (e.trajectory_key !== cleDeTrajectoire(CAMPAGNE, b, x.repetition)) defauts.push(`${er}.trajectory_key = ${rendu(e.trajectory_key)}`);
              for (const k of ['tokens', 'delivery_tokens', 'correction_tokens', 'turns'] as const) {
                if (!egalEntier(e[k], x[k])) defauts.push(`${er}.${k} = ${rendu(e[k])}, attendu ${String(x[k])}`);
              }
              if (!proche(e.correction_share, x.correction_share, 1e-9)) defauts.push(`${er}.correction_share = ${rendu(e.correction_share)}, attendu ${String(x.correction_share)}`);
              if (rendu(idsTries(e.red_at_turn0)) !== rendu(x.red_at_turn0)) defauts.push(`${er}.red_at_turn0 = ${rendu(e.red_at_turn0)}, attendu ${rendu(x.red_at_turn0)}`);
              if (rendu(idsTries(e.regressions_at_turn0)) !== rendu(x.regressions_at_turn0)) defauts.push(`${er}.regressions_at_turn0 = ${rendu(e.regressions_at_turn0)}, attendu ${rendu(x.regressions_at_turn0)}`);
              const c = estObjet(e.control) ? e.control : {};
              if (c.seed !== `t76-seed-${String(x.repetition)}-${String(n)}` || !egalEntier(c.satisfied, x.control.satisfied) || !egalEntier(c.total, x.control.total) || rendu(idsTries(c.regressions)) !== rendu([...x.control.regressions].sort())) {
                defauts.push(`${er}.control = ${rendu(e.control)}, attendu ${rendu({ seed: `t76-seed-${String(x.repetition)}-${String(n)}`, ...x.control })}`);
              }
              if (typeof c.commit_sha !== 'string' || c.commit_sha.length === 0) defauts.push(`${er}.control.commit_sha = ${rendu(c.commit_sha)}`);
              const hk = estObjet(e.hook) ? e.hook : {};
              if (!egalEntier(hk.intercepted, x.hook.intercepted) || !egalEntier(hk.chained_lost, x.hook.chained_lost)) defauts.push(`${er}.hook = ${rendu(e.hook)}, attendu ${rendu(x.hook)}`);
              const sa = estObjet(e.subagents) ? e.subagents : {};
              if (!egalEntier(sa.explore, x.subagents.explore) || !egalEntier(sa.other, x.subagents.other)) defauts.push(`${er}.subagents = ${rendu(e.subagents)}, attendu ${rendu(x.subagents)}`);
            }
          }
        }
        // Artefacts du stockage objet reel.
        if (s.artefacts.erreur !== null) defauts.push(`artefacts du stockage objet : ${court(s.artefacts.erreur, 400)}`);
        else {
          if (rendu(s.artefacts.json) !== rendu(na)) defauts.push('artefact json : sa valeur differe de net_analysis de stdout');
          const lignesTexte = (s.artefacts.texte ?? '').split('\n');
          const attendues = [
            `H1 ln(M/T) : ${ATTENDU_H1.reject ? 'rejetee' : 'non rejetee'}`,
            `H2 ln(H/M) : ${ATTENDU_H2.reject ? 'rejetee' : 'non rejetee'}`,
            ...BRAS.map((b) => `bras ${b} : cout total ${String(ATTENDU_TOTAL[b])}`),
          ];
          for (const l of attendues) if (!lignesTexte.includes(l)) defauts.push(`artefact texte : ligne ${JSON.stringify(l)} absente`);
        }
      }
      aucunDefaut(defauts, 'mesures-par-bras-et-par-periode-conformes');
    },
    CASE_TIMEOUT_MS,
  );

  /* ── II.7 : quatrieme bras O, prix et H3 ── */

  test(
    'T95.A1 — avec un quatrieme bras O : H1 et H2 inchanges, H3 = ln(prix O / prix T) apparie par repetition en famille propre (p_holm = p), et sa variante sur les repetitions 3 et suivantes ; sans bras O, H3 n est pas calcule',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const o = await scenarioO();
      exigePreconditionsO(o);
      // Discrimination : H3 dans la famille de Holm changerait p_holm(H2) (3 hypotheses au lieu de 2).
      exige(Math.min(1, 3 * ATTENDU_H2.p) !== ATTENDU_H2.p_holm, 'holm-a-trois-hypotheses-se-distingue', 'DONNEES-NON-DISCRIMINANTES (H3 dans Holm)');
      const defauts: string[] = [];
      const na = analyse(s);
      const na4 = o.appel.resultat !== null && estObjet(o.appel.resultat.net_analysis) ? o.appel.resultat.net_analysis : null;
      if (na === null) defauts.push(`aucun rapport net_analysis a trois bras (${messageEchec('bench net-analysis', s.appel)})`);
      else {
        const h3 = estObjet(na.H3) ? na.H3 : null;
        if (h3 === null) defauts.push(`trois bras : H3 absent (recu ${rendu(na.H3)}), attendu n = 0, p = null, reject = null`);
        else if (!egalEntier(h3.n, 0) || h3.p !== null || h3.reject !== null) defauts.push(`trois bras : H3 = ${rendu(h3)}, attendu n = 0, p = null, reject = null (aucun bras O)`);
        if (rendu(na.arms) !== rendu([...BRAS])) defauts.push(`trois bras : arms = ${rendu(na.arms)}, attendu ${rendu(BRAS)}`);
        if (estObjet(na.by_arm) && 'O' in na.by_arm) defauts.push('trois bras : by_arm.O present sans trajectoire O');
      }
      if (na4 === null) defauts.push(`aucun rapport net_analysis a quatre bras (${messageEchec('bench net-analysis (O)', o.appel)})`);
      else {
        if (o.appel.exit !== 0) defauts.push(`bench net-analysis (O) : sortie ${String(o.appel.exit)}, attendu 0`);
        if (rendu(na4.arms) !== rendu([...BRAS4])) defauts.push(`arms = ${rendu(na4.arms)}, attendu ${rendu(BRAS4)}`);
        defauts.push(...defautsH('H1 (quatre bras)', na4.H1, ATTENDU_H1), ...defautsH('H2 (quatre bras)', na4.H2, ATTENDU_H2));
        defauts.push(...defautsH3('H3', na4.H3, ATTENDU_H3, REPETITIONS));
        const sens = estObjet(na4.H3_sensitivity) ? na4.H3_sensitivity : null;
        if (sens === null) defauts.push(`H3_sensitivity absent (recu ${rendu(na4.H3_sensitivity)})`);
        else {
          if (!egalEntier(sens.from_repetition, 3)) defauts.push(`H3_sensitivity.from_repetition = ${rendu(sens.from_repetition)}, attendu 3`);
          defauts.push(...defautsH3('H3_sensitivity', sens, ATTENDU_H3_SENSIBILITE, [3, 4]));
        }
      }
      aucunDefaut(defauts, 'H3-et-H1-H2-inchanges-avec-un-quatrieme-bras');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T95.A2 — prix en dollars de chaque trajectoire de chaque bras, au tarif du modele de chaque appel du grand livre (table explicite) ; costs et by_arm incluent O ; un modele hors de la table fait echouer la commande, jamais un prix nul',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const o = await scenarioO();
      exigePreconditionsO(o);
      const defauts: string[] = [];
      const na = analyse(s);
      const na4 = o.appel.resultat !== null && estObjet(o.appel.resultat.net_analysis) ? o.appel.resultat.net_analysis : null;
      const verifierPrix = (et: string, r: Json, bras: readonly Bras4[]): void => {
        const tarifs = estObjet(r.tariffs) ? r.tariffs : {};
        for (const [m, t] of Object.entries(TARIFS_ATTENDUS)) {
          const e = estObjet(tarifs[m]) ? (tarifs[m] as Json) : {};
          for (const k of ['input', 'output', 'cache_write_1h', 'cache_read'] as const) {
            if (!proche(e[k], t[k], 1e-12)) defauts.push(`${et} tariffs["${m}"].${k} = ${rendu(e[k])}, attendu ${String(t[k])} $/Mjetons`);
          }
        }
        const prix = estObjet(r.prices) ? r.prices : {};
        const parBras = estObjet(r.by_arm) ? r.by_arm : {};
        for (const b of bras) {
          if (liste(prix[b]).length !== REPETITIONS.length) defauts.push(`${et} prices.${b} : ${String(liste(prix[b]).length)} trajectoire(s), attendu 4`);
          for (const rep of REPETITIONS) {
            const e = parRepetition(prix[b], rep);
            if (!proche(e?.usd, ATTENDU_PRIX[b][rep], 1e-9)) defauts.push(`${et} prices.${b} rep ${String(rep)}.usd = ${rendu(e?.usd)}, attendu ${String(ATTENDU_PRIX[b][rep])}`);
            if (e !== undefined && e.trajectory_key !== cleDeTrajectoire(CAMPAGNE, b, rep)) defauts.push(`${et} prices.${b} rep ${String(rep)}.trajectory_key = ${rendu(e.trajectory_key)}`);
          }
          const total = somme(REPETITIONS.map((rep) => ATTENDU_PRIX[b][rep]));
          const a = estObjet(parBras[b]) ? (parBras[b] as Json) : {};
          if (!proche(a.total_price_usd, total, 1e-9)) defauts.push(`${et} by_arm.${b}.total_price_usd = ${rendu(a.total_price_usd)}, attendu ${String(total)}`);
        }
      };
      if (na === null) defauts.push(`aucun rapport net_analysis a trois bras (${messageEchec('bench net-analysis', s.appel)})`);
      else verifierPrix('trois bras :', na, BRAS);
      if (na4 === null) defauts.push(`aucun rapport net_analysis a quatre bras (${messageEchec('bench net-analysis (O)', o.appel)})`);
      else {
        verifierPrix('quatre bras :', na4, BRAS4);
        const couts = estObjet(na4.costs) ? na4.costs : {};
        if (liste(couts.O).length !== REPETITIONS.length) defauts.push(`costs.O : ${String(liste(couts.O).length)} trajectoire(s), attendu 4`);
        for (const r of REPETITIONS) {
          const e = parRepetition(couts.O, r);
          if (!egalEntier(e?.tokens, ATTENDU_COUTS_O[r])) defauts.push(`costs.O rep ${String(r)}.tokens = ${rendu(e?.tokens)}, attendu ${String(ATTENDU_COUTS_O[r])}`);
          if (e !== undefined && e.trajectory_key !== cleDeTrajectoire(CAMPAGNE, 'O', r)) defauts.push(`costs.O rep ${String(r)}.trajectory_key = ${rendu(e.trajectory_key)}`);
        }
        const bo = estObjet(na4.by_arm) && estObjet(na4.by_arm.O) ? (na4.by_arm.O as Json) : null;
        if (bo === null) defauts.push('by_arm.O absent');
        else {
          if (!egalEntier(bo.total_cost, ATTENDU_TOTAL_O)) defauts.push(`by_arm.O.total_cost = ${rendu(bo.total_cost)}, attendu ${String(ATTENDU_TOTAL_O)}`);
          const bd = estObjet(bo.breakdown) ? bo.breakdown : {};
          if (!egalEntier(bd.total, ATTENDU_TOTAL_O)) defauts.push(`by_arm.O.breakdown.total = ${rendu(bd.total)}, attendu ${String(ATTENDU_TOTAL_O)}`);
          if (rendu(liste(bo.periods).map((p) => indexDePeriode(p.period))) !== rendu([...PERIODES])) defauts.push(`by_arm.O.periods = ${rendu(liste(bo.periods).map((p) => p.period))}`);
        }
      }
      // Un modele hors de la table : la commande echoue en le nommant, sans rapport.
      const sortieInconnu = o.inconnu.tentatives.map((t) => `${t.stdout}${t.stderr}`).join('\n');
      if (o.inconnu.exit === 0) defauts.push(`campagne au modele inconnu : sortie 0, attendu non nulle (prix jamais nul ni devine)`);
      if (o.inconnu.resultat !== null && estObjet(o.inconnu.resultat.net_analysis)) defauts.push('campagne au modele inconnu : un net_analysis a ete rendu');
      if (!sortieInconnu.includes(MODELE_INCONNU)) defauts.push(`campagne au modele inconnu : la sortie ne nomme pas ${MODELE_INCONNU} (${court(sortieInconnu, 300)})`);
      aucunDefaut(defauts, 'prix-par-trajectoire-et-tarifs-conformes');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T95.A3 — avec un quatrieme bras O, les mesures, les couts, les prix et la ventilation de T, M et H sont identiques a ceux de la campagne a trois bras ; artefact texte avec les lignes de H3 et du bras O',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const o = await scenarioO();
      exigePreconditionsO(o);
      const defauts: string[] = [];
      const na = analyse(s);
      const na4 = o.appel.resultat !== null && estObjet(o.appel.resultat.net_analysis) ? o.appel.resultat.net_analysis : null;
      if (na === null || na4 === null) defauts.push(`rapport absent (trois bras : ${String(na !== null)}, quatre bras : ${messageEchec('bench net-analysis (O)', o.appel)})`);
      else {
        const pris = (r: Json, champ: string): Json => (estObjet(r[champ]) ? (r[champ] as Json) : {});
        for (const b of BRAS) {
          for (const champ of ['by_arm', 'costs', 'prices'] as const) {
            if (pris(na, champ)[b] === undefined) defauts.push(`trois bras : ${champ}.${b} absent`);
            else if (rendu(pris(na, champ)[b]) !== rendu(pris(na4, champ)[b])) defauts.push(`${champ}.${b} differe entre trois et quatre bras : ${court(rendu(pris(na4, champ)[b]), 200)}`);
          }
        }
        for (const champ of ['H1', 'H2', 'test_share', 'periods', 'categories', 'alpha'] as const) {
          if (rendu(na[champ]) !== rendu(na4[champ])) defauts.push(`${champ} differe entre trois et quatre bras : ${court(rendu(na4[champ]), 200)} au lieu de ${court(rendu(na[champ]), 200)}`);
        }
        if (o.artefacts.erreur !== null) defauts.push(`artefacts (O) : ${court(o.artefacts.erreur, 400)}`);
        else {
          if (rendu(o.artefacts.json) !== rendu(na4)) defauts.push('artefact json (O) : sa valeur differe de net_analysis de stdout');
          const lignesTexte = (o.artefacts.texte ?? '').split('\n');
          const attendues = [
            `H1 ln(M/T) : ${ATTENDU_H1.reject ? 'rejetee' : 'non rejetee'}`,
            `H2 ln(H/M) : ${ATTENDU_H2.reject ? 'rejetee' : 'non rejetee'}`,
            `H3 ln(prix O/prix T) : ${ATTENDU_H3.reject ? 'rejetee' : 'non rejetee'}`,
            ...BRAS.map((b) => `bras ${b} : cout total ${String(ATTENDU_TOTAL[b])}`),
            `bras O : cout total ${String(ATTENDU_TOTAL_O)}`,
          ];
          for (const l of attendues) if (!lignesTexte.includes(l)) defauts.push(`artefact texte (O) : ligne ${JSON.stringify(l)} absente`);
        }
      }
      aucunDefaut(defauts, 'trois-bras-inchanges-et-texte-a-quatre-bras');
    },
    CASE_TIMEOUT_MS,
  );
});
