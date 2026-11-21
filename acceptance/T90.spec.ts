/**
 * acceptance/T90.spec.ts — suite d'acceptation de la tache T90.
 *
 * Cas requis (verification/cases.extensions.lock.json, gele) :
 *   T90.A1 behaviour — lance par `bench pilot-conduct --provider claude-cli
 *                      --live` avec un faux executable `claude` qui emet un flux
 *                      `stream-json` (messages repetes sous un meme `message.id`,
 *                      blocs `tool_use` et `tool_result`, messages de sous-agent
 *                      portant `parent_tool_use_id`) et des evenements OTEL
 *                      `api_request`, `tool_decision` et `tool_result` vers le
 *                      collecteur de la session, le banc persiste exactement une
 *                      ligne par appel au modele, avec les jetons de sortie de
 *                      `api_request` et non ceux du flux, chaque outil rattache a
 *                      son appel emetteur par `request_id`, et les sommes par
 *                      compte egales a `modelUsage`
 *   T90.A2 behaviour — sur une session fabriquee dont la ventilation est connue,
 *                      la categorie de chaque outil, le cout direct et le cout de
 *                      persistance sont ceux calcules a la main, et leur somme par
 *                      session est egale a `modelUsage`
 *   T90.A3 behaviour — un `api_request` manquant, une somme differente de
 *                      `modelUsage`, ou un outil inconnu produisent chacun un
 *                      echec nomme distinct qui conserve les donnees brutes,
 *                      jamais une ligne silencieuse, et, hors `--output-format`,
 *                      `--verbose`, les variables OTEL et l'adresse du collecteur,
 *                      l'argv et l'environnement de la session sont identiques
 *                      octet pour octet a ceux qu'elle recoit sans T90
 *
 * ─────────────────────────────────────────────────────────────────────── I
 * D'OU CETTE SUITE TIENT CE QU'ELLE OBSERVE
 *
 * T90 est une tache d'extension ; son `spec_source` epingle ADR-027 L196-202.
 * Le contrat derive :
 *   - d'ADR-027 decision 3 (telemetrie fine, grand livre par appel, categories,
 *     cout direct et cout de persistance, reconciliation exacte, ecart = echec
 *     nomme) et du bloc T90 (verbatim ci-dessus) ;
 *   - des faits 5, 6 et 8 d'ADR-027 (sonde reelle du 13/11/2026, `claude`
 *     2.1.323) que le faux `claude` reproduit : `stream-json --verbose` donne un
 *     `message.id` par appel, repete sur une ligne par bloc avec un usage
 *     identique, dont les `output_tokens` sont SOUS-COMPTES (117 au lieu de 499
 *     dans la sonde) ; OTEL (`CLAUDE_CODE_ENABLE_TELEMETRY=1`, OTLP HTTP/JSON
 *     vers 127.0.0.1) emet `claude_code.api_request` par appel (jetons exacts,
 *     `request_id`, `agent_id` pour un sous-agent) et `tool_decision` /
 *     `tool_result` portant le `request_id` de l'appel emetteur ; la somme des
 *     `api_request` egale `modelUsage` pour les quatre comptes ; l'outil des
 *     sous-agents s'appelle `Task` (fait 7) ;
 *   - des suites PROUVEES dont elle reprend le socle sans le reinventer :
 *     acceptance/T89.spec.ts (faux `claude` et sa garde de PATH, module de
 *     derivation, journal par session, comparaison de l'environnement a la liste
 *     blanche de T78), acceptance/T78.spec.ts, acceptance/T47.spec.ts.
 * Aveuglement PROCEDURAL (ADR-001) : aucune implementation de T90 n'existait a
 * l'ecriture. L'auteur a lu, en lecture seule, le lanceur de session EXISTANT
 * (`launchClaudeCliPeriod` de @bench/agents, aujourd'hui `--output-format
 * json`) ; aucune valeur attendue n'en est tiree, hors la reference « sans
 * T90 » de l'argv (III.A3), enregistree depuis ce code AVANT T90 dans
 * acceptance/fixtures/claude-cli/t90-argv-sans-t90.json.
 *
 * ─────────────────────────────────────────────────────────────────────── II
 * CONTRAT FIXE ICI POUR L'IMPLEMENTEUR (ADR-027 ne fixe pas de noms)
 *
 * 1. LANCEMENT. Chaque session `claude -p` du candidat recoit, a la place de
 *    `--output-format json`, `--output-format stream-json` et `--verbose` (une
 *    fois chacun, n'importe ou apres le prompt) ; rien d'autre ne change dans
 *    l'argv, hors l'ajout de `Task` a la valeur de `--allowedTools` par T91
 *    (ADR-027 decision 5, evolution tracee : III.A3).
 *    ENVIRONNEMENT : celui de la session reste EXACTEMENT celui qu'elle recoit
 *    sans T90 (liste blanche de T78, TMPDIR/TMP/TEMP et CLAUDE_CONFIG_DIR de
 *    T78/T89) : AUCUNE variable en plus, en moins ou changee, OTEL compris —
 *    T78.A1 interdit tout `CLAUDE_CODE_*` dans l'environnement d'une session,
 *    et T78/T89 le comparent a la liste blanche ; y poser la telemetrie les
 *    ferait regresser.
 *    TELEMETRIE PAR LA CONFIGURATION DE LA TRAJECTOIRE : avant CHAQUE session,
 *    le banc ecrit dans `$CLAUDE_CONFIG_DIR/settings.json` (le dossier de
 *    configuration de la trajectoire, deja fourni par T78/T89) une cle `env`
 *    (objet) contenant CLAUDE_CODE_ENABLE_TELEMETRY=1, OTEL_LOGS_EXPORTER=otlp,
 *    OTEL_EXPORTER_OTLP_PROTOCOL=http/json et
 *    OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:<port> (boucle locale ;
 *    `localhost` admis), l'adresse d'un collecteur OTLP du banc ouvert pour
 *    CETTE session. D'autres `OTEL_*` y sont admises (OTEL_METRICS_EXPORTER,
 *    …), aucune autre `CLAUDE_CODE_*`. Les autres cles eventuelles de
 *    settings.json sont preservees ; rien d'autre n'y est contraint. La CLI
 *    reelle 2.1.323 exporte bien sa telemetrie ainsi, sans aucune variable
 *    CLAUDE_CODE_* ni OTEL_* dans l'environnement du processus (mesure de
 *    l'orchestrateur). Le collecteur repond 2xx a `POST /v1/logs` et
 *    `POST /v1/metrics` (OTLP JSON) et ne se ferme qu'apres la fin du processus.
 *    Aucune variable n'est ajoutee pour le faux : comme la CLI, il determine sa
 *    telemetrie sur process.env recouvert par la cle `env` du settings.json de
 *    CLAUDE_CONFIG_DIR.
 *
 * 2. TABLES (PostgreSQL de `--postgres-database`), `session_id` = le
 *    `session_id` de la ligne `system/init` du flux (celui de
 *    `bench_claude_cli_periods`). Noms de colonnes EXACTS ; types libres tant
 *    que `row_to_json` rend des nombres (ou chaines decimales) et un booleen :
 *    - `bench_token_ledger_sessions` — une ligne par session lancee :
 *        session_id, status ('reconcilie' ou l'un des trois codes de II.5),
 *        raw_stream (stdout COMPLET de la session, octet pour octet),
 *        raw_otel (tableau JSON des corps OTLP recus sur /v1/logs, tels que
 *        recus : chacun egal, en JSON, a un corps POSTe ; /v1/metrics libre) ;
 *    - `bench_token_ledger` — UNE LIGNE PAR APPEL AU MODELE (par `api_request`,
 *      donc par `message.id` distinct du flux) :
 *        session_id, rank (1, 2, … dans l'ordre des `api_request`, sous-agents
 *        compris), request_id, message_id (le `message.id` apparie),
 *        agent_id (NULL pour l'agent principal, l'`agent_id` OTEL d'un
 *        sous-agent), parent_tool_use_id (NULL, ou le `parent_tool_use_id` du
 *        flux : l'id du `Task` qui l'a lance), model, input_tokens,
 *        output_tokens, cache_read_tokens, cache_creation_tokens — les quatre
 *        comptes de `api_request` (jamais `usage.output_tokens` du flux) ;
 *    - `bench_token_ledger_tools` — une ligne par `tool_use` :
 *        session_id, tool_use_id, request_id (de l'appel EMETTEUR, lu dans
 *        `tool_decision` / `tool_result`), tool_name, category (II.3),
 *        input_size_bytes (II.4), result_size_bytes (`tool_result_size_bytes`),
 *        duration_ms (`duration_ms` de `tool_result`), success (booleen,
 *        `success` de `tool_result`), rejected (booleen, colonne a declarer :
 *        true pour un appel rejete par la CLI de II.6, false pour tout autre
 *        tool_use ; les autres colonnes d'un appel rejete sont fixees en II.6) ;
 *    - `bench_token_ledger_costs` — au plus une ligne par categorie (absente =
 *      zeros) : session_id, category, input_tokens, direct_output_tokens,
 *      direct_cache_creation_tokens, persistence_cache_read_tokens (II.4).
 *    Les trois dernieres ne recoivent RIEN pour une session en echec (II.5).
 *    Appariement flux / OTEL : par agent (principal, ou `parent_tool_use_id` ↔
 *    `agent_id`), le k-ieme `message.id` distinct va au k-ieme `api_request`
 *    (ordre `event.sequence`), dont l'entree, le cache lu et le cache ecrit
 *    concordent (fait 5) ; les `tool_use_id` partages confirment.
 *    Les entiers OTEL arrivent en `intValue` nombre OU chaine decimale
 *    (protobuf-JSON), la session A2 utilise la seconde forme. FAIT REEL (CLI
 *    2.1.323, base F-PLATFORM-NET) : les attributs entiers de `tool_result`
 *    (`tool_result_size_bytes`, `duration_ms`, `tool_input_size_bytes`)
 *    arrivent en `stringValue` decimal (`{"stringValue":"16805"}`) ; ils sont
 *    lus comme des entiers (la session CIBLES, E5, utilise cette forme).
 *
 * 3. CATEGORIES (une par `tool_use`, `texte` pour le reste) :
 *      Read, Grep, Glob, Edit, Write — le nom de l'outil ;
 *      Bash:tests   — `input.command` correspond a
 *                     /\bnpm (run )?test\b|\bnode --test\b|\bnpx (vitest|jest)\b/
 *      Bash:serveur — sinon, /\bnpm (run )?start\b|\bnode server\b|\b(kill|pkill|killall)\b/
 *      Bash:autre   — tout autre Bash ;
 *      Task:Explore — `input.subagent_type` === 'Explore' ; Task:autre sinon ;
 *      texte        — sortie des appels sans outil, et ce que II.4 y renvoie.
 *    Tout autre nom d'outil EXECUTE est INCONNU (II.5) ; un appel rejete par la
 *    CLI comme outil inexistant suit II.6.
 *
 * 4. VENTILATION (en jetons, par session ; agent = contexte : l'agent principal
 *    et chaque sous-agent ont le leur ; un sous-agent est ventile comme tout
 *    agent, avec les categories de SES outils) :
 *    - taille de l'appel d'un outil = octets UTF-8 de JSON.stringify(input) ;
 *    - SORTIE d'un appel (`output_tokens` de `api_request`) : repartie entre
 *      SES `tool_use` au prorata de la taille de leurs appels ; a `texte` s'il
 *      n'en emet aucun (cout direct, `direct_output_tokens`) ;
 *    - CACHE ECRIT d'un appel : reparti entre les resultats recus par son agent
 *      depuis l'appel precedent de cet agent, au prorata de
 *      `tool_result_size_bytes` ; a `texte` s'il n'y en a aucun (premier appel
 *      de l'agent) (cout direct, `direct_cache_creation_tokens`). La part d'un
 *      resultat est sa TAILLE EN JETONS t(r), et le resultat est dit ECRIT par
 *      cet appel ;
 *    - CACHE LU d'un appel j : les resultats « encore presents » sont ceux de son
 *      agent ecrits par un appel ANTERIEUR a j. Avec S = somme de leurs t(r) et
 *      T = max(cache lu, S), le cache lu est reparti entre ces resultats (poids
 *      t(r)) et `texte` (poids T − S) : chaque resultat recoit donc t(r) quand
 *      S ≤ cache lu (cout de persistance, `persistence_cache_read_tokens`) ;
 *    - ENTREE NON CACHEE (`input_tokens`) : a `texte` ;
 *    - ARRONDI de toute repartition de N jetons sur des poids w_i : part_i =
 *      floor(N·w_i/W), puis un jeton de plus aux plus grands restes
 *      (N·w_i mod W), a egalite dans l'ordre d'apparition. Ainsi, par session,
 *      Σ input_tokens, Σ direct_output_tokens, Σ direct_cache_creation_tokens
 *      et Σ persistence_cache_read_tokens egalent les quatre comptes de
 *      `modelUsage` (tous modeles).
 *
 * 5. ECHECS NOMMES (A3). La session est en echec si : un `message.id` du flux
 *    n'a pas d'`api_request` → `api_request_manquant` ; sinon un `tool_use`
 *    EXECUTE (tout `tool_use` qui n'est pas un appel rejete de II.6) porte un nom
 *    hors {Read, Grep, Glob, Edit, Write, Bash, Task} → `outil_inconnu` ;
 *    (SC-011) un evenement system/init du flux annonce dans `tools` un nom hors
 *    de cette liste → `outils_exposes` (meme sans aucun appel a cet outil :
 *    l'exposition seule change le contexte du candidat, donc son cout) ;
 *    sinon la somme des `api_request` differe de `modelUsage` sur un compte d'un
 *    modele → `somme_differente_de_model_usage`. Alors : `status` = ce code,
 *    raw_stream et raw_otel conserves, AUCUNE ligne dans les trois autres tables
 *    pour cette session, et la periode echoue (`bench pilot-conduct` sort non
 *    nul) en citant le code sur sa sortie ou son erreur standard.
 *
 * 6. APPELS REJETES PAR LA CLI COMME OUTIL INEXISTANT. FAIT REEL (premier
 *    passage F-PLATFORM-NET, `claude` 2.1.323) : une session a emis un
 *    `tool_use` `"name": "bash"` (minuscules), input `{command: …}` ; la CLI ne
 *    l'a PAS execute, le bloc `tool_result` suivant etait
 *      {"type":"tool_result","content":"<tool_use_error>Error: No such tool
 *       available: bash. Tool names are case-sensitive: call Bash
 *       instead.</tool_use_error>","is_error":true,"tool_use_id":…}
 *    et le candidat a continue normalement ; le grand livre l'a classe
 *    `outil_inconnu` et la periode a echoue. Un tel appel n'est PAS un echec.
 *    RECONNAISSANCE : un `tool_use` dont le bloc `tool_result` du flux a
 *    `is_error: true` et un contenu contenant `No such tool available`. OTEL :
 *    la CLI 2.1.323 est du bytecode, son chemin d'export n'est pas lisible ; le
 *    faux n'emet pour cet appel AUCUN evenement d'outil (ni `tool_decision`, ni
 *    `tool_result`), le cas le plus strict : rien de cet appel ne peut etre lu
 *    dans OTEL, hors l'`api_request` de son appel emetteur. Alors :
 *    - CATEGORIE : celle de l'outil autorise (II.3) dont le nom egale le sien
 *      sans tenir compte de la casse, avec son input (`bash` → Bash, classe
 *      selon `input.command` : ici `Bash:autre` ; `read` → Read) ; sans
 *      correspondance (`frobnicate`), `texte` ;
 *    - LIGNE de `bench_token_ledger_tools` : tool_use_id ; request_id = celui
 *      de son appel EMETTEUR (l'`api_request` apparie au `message.id` qui porte
 *      le bloc, II.2) ; tool_name = le nom TEL QU'EMIS (`bash`) ; category
 *      ci-dessus ; input_size_bytes (II.4) ; result_size_bytes = octets UTF-8 du
 *      contenu de son `tool_result` dans le flux ; duration_ms NULL ; success
 *      false ; rejected = true ;
 *    - VENTILATION (II.4) comme tout outil, dans sa categorie : part de la
 *      sortie de son appel emetteur au prorata de la taille de son appel ; son
 *      resultat est recu par son agent a la place de son `tool_result` dans le
 *      flux (avant l'appel suivant de cet agent), pese result_size_bytes dans
 *      le cache ecrit de cet appel suivant, puis reste present (cache lu). La
 *      reconciliation de II.4 reste EXACTE (Σ = modelUsage).
 *    Un outil hors liste EXECUTE (son `tool_result` est ordinaire, meme en
 *    erreur, et OTEL porte son `tool_decision` / `tool_result`) reste
 *    `outil_inconnu` (II.5).
 *
 * 7. (numero reserve.)
 *
 * 9. GENRES DE `Bash:autre` ET CIBLES (sous-ventilation ; les onze categories
 *    et leur ventilation de II.4 restent EXACTEMENT celles d'avant).
 *    GENRE de chaque outil `Bash:autre`, sur `input.command`, dans cet ordre,
 *    apres retrait des `N>&M` et des `> /dev/null` (`2>/dev/null` compris) :
 *      ecriture — `<<`, `python`/`python3`, `node -e`, `sed -i`, `tee`, une
 *                 redirection `>` ou `>>`, `mv|cp|rm|mkdir|touch|chmod`,
 *                 `npm i|npm install`, `perl -pi` ;
 *      git      — sinon `git add|commit|stash|reset|checkout` ;
 *      lecture  — sinon `cat|sed|head|tail|grep|rg|ls|find|wc|nl|awk|less|
 *                 tree|diff|jq` ou `git diff|log|show|status|grep` ;
 *      autre    — sinon.
 *    CIBLE d'un chemin RELATIF au depot du candidat (un chemin absolu sous le
 *    `cwd` de system/init y est ramene ; `./` retire) : `test` si un segment
 *    vaut test, tests, __tests__ ou spec, ou si le nom finit par
 *    `.test.<ext>` / `.spec.<ext>` ; sinon `docs` sous `docs/` ou en `.md`,
 *    `.yaml`, `.yml` ; sinon `prod` pour du code (`.js`, `.mjs`, `.cjs`, `.ts`,
 *    `.json` hors `package-lock.json`, `src/**`, `lib/**`) ; sinon `autre`.
 *    CIBLES d'un outil : Read, Edit, Write (`file_path`), Grep (`path`), Glob
 *    (`path` + `/` + `pattern`, ou celui des deux qui est present) : la cible
 *    de ce chemin (absent : `autre`) ; Bash de
 *    genre lecture ou ecriture : les cibles DISTINCTES test, prod, docs des
 *    chemins nommes dans la commande, dans l'ordre de premiere apparition
 *    (aucune : `autre`) ; aucune cible pour les autres outils.
 *    COUT : chaque outil recoit dans II.4 des parts (sortie, cache ecrit, cache
 *    lu) de sa categorie ; le cout d'un genre est la somme des parts de ses
 *    outils `Bash:autre`, et la somme des quatre genres egale EXACTEMENT le
 *    cout `Bash:autre` ; le cout d'un outil a plusieurs cibles est reparti par
 *    part egale entre elles, composante par composante, par l'ARRONDI de II.4
 *    (poids egaux, un jeton de plus aux premieres) ; par portee (Read, Grep,
 *    Glob, Edit, Write, lecture, ecriture) la somme des cibles egale EXACTEMENT
 *    le cout de la categorie ou du genre. Entree non cachee : toujours 0 ici.
 *    TABLES (memes regles que II.2 ; absentes = zeros ; rien pour une session
 *    en echec) :
 *    - `bench_token_ledger_bash_autre` : session_id, genre, input_tokens,
 *      direct_output_tokens, direct_cache_creation_tokens,
 *      persistence_cache_read_tokens ;
 *    - `bench_token_ledger_targets` : session_id, scope (Read, Grep, Glob,
 *      Edit, Write, lecture, ecriture), target (test, prod, docs, autre), et
 *      les quatre memes comptes ;
 *    - `bench_token_ledger_tools` gagne `bash_genre` (le genre d'un
 *      `Bash:autre`, NULL sinon) et `targets` (tableau des cibles de l'outil
 *      dans l'ordre ci-dessus, NULL pour un outil sans cible).
 *
 * 10. RECONSTRUCTION. `bench token-ledger-rebuild --campaign-id <id>
 *    --postgres-database <db>` recalcule, pour chaque session de
 *    `bench_token_ledger_sessions` dont `campaign_id` commence par `<id>--`
 *    (les trajectoires de la campagne de pilot-conduct), le grand livre depuis
 *    ses `raw_stream` et `raw_otel` persistes, et remplace, en une transaction
 *    par session, ses lignes dans toutes les tables du grand livre (statut et
 *    detail de la session, appels, outils, couts, genres, cibles). Idempotente.
 *    Sortie 0 et, sur stdout, un objet JSON : `sessions_rebuilt` (nombre) et
 *    `sessions` (tableau de {session_id, status}).
 *
 * 8. CONNEXIONS KEEP-ALIVE DU COLLECTEUR. FAIT REEL (passage court
 *    F-PLATFORM-NET, session 6cce00a0, 16/11/2026) : la CLI exporte ses lots
 *    OTLP toutes les 5 s environ sur une connexion HTTP keep-alive ; deux lots
 *    consecutifs (02:03:30 a 02:03:42, l'`api_request` de
 *    req_011Ch5nWUweVSqHZP4jDmiuP et trois Edit) n'ont jamais atteint le
 *    collecteur, et la session a echoue en `api_request_manquant`. Le
 *    collecteur de session (II.1) gardait le delai d'inactivite keep-alive par
 *    defaut de Node, 5 s : egal a l'intervalle d'export, il ferme la socket au
 *    moment ou l'exportateur la reutilise (ECONNRESET, lot abandonne). EXIGENCE :
 *    une connexion keep-alive restee inactive bien plus longtemps que
 *    l'intervalle d'export (6 s ici) reste ouverte, et un envoi qui la
 *    reutilise est recu. Le plan A2 porte `pause_keepalive_ms` : son faux
 *    envoie ses deux lots /v1/logs sur UNE socket keep-alive, separes de 6 s.
 *
 * Aucun export n'est impose : la suite n'observe que le processus et la base.
 *
 * ────────────────────────────────────────────────────────────────────── III
 * LES EXECUTIONS ET CE QUE CHAQUE CAS ASSERTE
 *
 * Faux `claude` : acceptance/fixtures/claude-cli/bin/claude + module de
 * derivation t90-grand-livre-derive.mjs (lit l'argv : `stream-json --verbose`
 * → flux ; `stream-json` sans `--verbose` → erreur comme la CLI ; sinon le
 * seul objet `result` ; OTEL seulement si l'environnement EFFECTIF —
 * process.env recouvert par la cle `env` de `$CLAUDE_CONFIG_DIR/settings.json`,
 * comme la CLI — porte la telemetrie de II.1, POSTe en deux lots avant la fin
 * du processus ; le journal enregistre settings.json tel que lu au lancement et
 * la provenance de chaque variable de telemetrie ; un `tool_use` marque
 * `rejete` est rejoue comme la CLI rejette un outil inexistant, II.6). Plans de
 * session : t90-session-a1.json, t90-session-a2.json, t90-session-rejets.json. F-PLATFORM, un clone, un bras,
 * une repetition, chaque execution dans SA base et SON seau :
 *   E1 : plan A1, deux periodes (deux sessions) ;
 *   E2 : plan A2, une periode ;
 *   P1, P2, P3 : plan A1, une periode, panne api_request_manquant (M3 sans
 *        api_request), somme_differente_de_model_usage (+7 jetons de sortie),
 *        outil_inconnu (le Glob devient WebFetch) ;
 *   E3 : plan A1 VOLUMINEUX, une periode : le plan A1 dont quatre resultats
 *        d'outils sont agrandis (Read a 1 Mio, Read xr du sous-agent 1 Mio,
 *        journal de tests du Bash b1 768 Kio, Grep xg 256 Kio : plusieurs
 *        dizaines de milliers de lignes), ecrit par la suite dans son repertoire
 *        jetable (VOLUMINEUX_A1). Le stdout stream-json de la session depasse
 *        3 Mio, comme une session reelle (premier passage reel F-PLATFORM-NET :
 *        `spawnSync psql E2BIG`, une ecriture en base passait la requete en
 *        argument de `psql -c`, que Linux borne a 128 Kio par chaine). Les
 *        comptes de jetons sont ceux de A1 : la session reste exactement
 *        reconciliable.
 *   E4 : plan REJETS (t90-session-rejets.json), une periode : trois appels
 *        rejetes par la CLI (II.6) — `bash` `ls -la src` (→ Bash:autre), `read`
 *        (→ Read), `frobnicate` (→ texte) — parmi des outils executes (Read,
 *        Grep, Bash `npm test` en erreur ordinaire) ; aucun evenement OTEL
 *        d'outil pour les trois rejetes ;
 *   P4 : plan REJETS, une periode, panne outil_inconnu : le Bash `npm test`
 *        (resultat en erreur ORDINAIRE) devient WebFetch, outil hors liste
 *        REELLEMENT EXECUTE (tool_decision et tool_result OTEL), a cote des trois
 *        appels rejetes.
 *   E5 : plan CIBLES (t90-session-cibles.json), une periode : entiers des
 *        `tool_result` OTEL en `stringValue` (CLI 2.1.323) ; Bash:autre des
 *        quatre genres ; Read et Edit sur `test/x.test.js`, Read sur
 *        `src/a.js`, Bash `cat docs/spec.md test/y.test.js`, Bash
 *        `python3 - <<'EOF'` ecrivant `server.js`.
 *   P5 : plan A1, une periode, panne outils_exposes (SC-011) : l'evenement
 *        system/init annonce `Monitor` en plus des outils exposes, sans
 *        qu'aucun tool_use ne l'appelle. Le faux, comme la CLI 2.1.323, annonce
 *        dans l'init les 27 outils de la CLI si l'argv ne porte pas `--tools`,
 *        et exactement la liste de `--tools` sinon.
 *
 *   A1 — E1 sort 0 ; chaque session a recu `stream-json --verbose`, son
 *        collecteur a accepte tous les envois ; `status` 'reconcilie' ; ses
 *        lignes de `bench_token_ledger` sont EXACTEMENT celles du plan (une par
 *        appel, rang, request_id, message_id, agent_id, parent_tool_use_id,
 *        modele, quatre comptes de `api_request`) ; ses outils sont ceux du
 *        plan, rattaches a leur appel emetteur ; sommes par modele = modelUsage ;
 *        sommes des couts = modelUsage ; aucune ligne d'une autre session ;
 *        raw_stream = stdout de la session, octet pour octet (longueur et
 *        SHA-256). Puis E3 (session volumineuse) : sort 0, et les MEMES
 *        controles, raw_stream integral compris (plus de 3 Mio, empreinte
 *        egale a celle du stdout journalise par le faux). Un `E2BIG` sur la
 *        sortie de pilot-conduct est diagnostique comme tel.
 *        RECONSTRUCTION (II.10), sur E1 puis E3 : les lignes de la campagne
 *        dans les six tables du grand livre sont relevees (`created_at` des
 *        sessions mis a part) ; puis la base est ABIMEE comme par un banc
 *        anterieur (couts et genres d'une session supprimes, ses outils
 *        reclasses `texte` sans taille de resultat ni genre ni cible, son statut
 *        mis a `outil_inconnu`) ; `bench token-ledger-rebuild` sort 0, rend
 *        `sessions_rebuilt` = nombre de sessions de l'execution, chacune
 *        `reconcilie`, et les six tables redeviennent IDENTIQUES au releve ; un
 *        second appel rend le meme JSON et laisse les tables identiques
 *        (idempotence).
 *   A2 — E2 : les memes controles, plus la table des couts egale A LA LIGNE a :
 *
 *          categorie     entree  sortie  cache ecrit  cache lu (persistance)
 *          Read               0     122          410        800
 *          Grep               0     288          420       1500
 *          Glob               0      75          100        500
 *          Edit               0     312           60        180
 *          Write              0     276           20         60
 *          Bash:tests         0     120          900       1800
 *          Bash:serveur       0     160           15         15
 *          Bash:autre         0     124           45         45
 *          Task:Explore       0     236          100        400
 *          Task:autre         0     200           90          0
 *          texte             25     890        10000      35000
 *          total             25    2803        12160      40300  (= modelUsage)
 *
 *        Calcul a la main (t(r) en jetons ; tailles d'appel en octets) :
 *        SORTIE — M1 273 sur g1:r1 = 25:66 → 75/198 ; M2 288 sur d1:t1 =
 *        26:118 → 52/236 ; E1 90 → r2 ; M3 588 sur e1:w1 = 78:69 → 312/276 ;
 *        M4 120 → b1 ; M5 284 sur b2:b3 = 80:62 → 160/124 ; M6 200 → t2 ; G1
 *        70 → d3 ; E2 150, G2 330, M7 410 → texte (890).
 *        CACHE ECRIT — M1 5000, E1 3000, G1 2000 → texte (10000) ; M2 400 sur
 *        g1:r1 = 200:600 octets → t(g1)=100, t(r1)=300 ; E2 120 → t(r2)=120 ;
 *        M3 300 sur d1:t1 = 1000:500 → 200/100 (d1 arrive avant E1, t1 apres
 *        E2 : tous deux recus par M entre M2 et M3) ; M4 80 sur e1:w1 = 120:40
 *        → 60/20 ; M5 900 → t(b1)=900 ; M6 60 sur b2:b3 = 50:150 → 15/45 ; G2
 *        210 → t(d3)=210 ; M7 90 → t(t2)=90.
 *        CACHE LU — M2 5000 (rien de present) → texte ; M3 5400 : g1 100, r1 300,
 *        texte 5000 ; M4 5700 : + d1 200, t1 100 ; M5 5780 : + e1 60, w1 20 ;
 *        M6 6680 : + b1 900 ; M7 6740 : + b2 15, b3 45 ; E2 3000 et G2 2000 :
 *        rien de present (r2 et d3 sont ecrits par E2 et G2) → texte. D'ou
 *        Glob 5×100, Grep 5×300 (r1), Read 4×200 (d1), Task:Explore 4×100,
 *        Edit 3×60, Write 3×20, Bash:tests 2×900, Bash:serveur 15, Bash:autre
 *        45, texte 5000+5000×5+3000+2000 = 35000. ENTREE : 3+2+4+1+2+1+2+1+5+1+3
 *        = 25 → texte.
 *        Puis E4 (appels rejetes, II.6) : sort 0, `status` 'reconcilie' (un
 *        `outil_inconnu` ici est l'echec que II.6 supprime), les memes controles
 *        de grand livre et d'outils, PLUS la colonne `rejected` (true pour b0, r0,
 *        f0, false pour les autres), duration_ms NULL et success false pour les
 *        rejetes, result_size_bytes = octets du message de la CLI, request_id de
 *        l'appel emetteur sans OTEL ; et la table des couts egale A LA LIGNE a :
 *
 *          categorie     entree  sortie  cache ecrit  cache lu (persistance)
 *          Read               0     223          715       1333
 *          Grep               0      66          492        492
 *          Bash:tests         0     120          900          0
 *          Bash:autre         0     139           82        164
 *          texte              8     172         4061      12061
 *          (autres)           0       0            0          0
 *          total              8     720         6250      14050  (= modelUsage)
 *
 *        Calcul a la main (tailles d'appel b0 24, rd 28, r0 29, f0 40, gr 31,
 *        t1 44 ; resultats rejetes = message de la CLI : b0 `bash` 119 octets,
 *        r0 `read` 119, f0 `frobnicate` 74 ; rd 900, gr 600, t1 2400) :
 *        SORTIE — R1 301 sur b0:rd = 24:28 → 139/162 ; R2 211 sur r0:f0:gr =
 *        29:40:31 → 61/84/66 (restes 19, 40, 41) ; R3 120 → t1 ; R4 88 → texte.
 *        CACHE ECRIT — R1 4000 → texte ; R2 700 sur b0:rd = 119:900 → 82/618 ;
 *        R3 650 sur r0:f0:gr = 119:74:600 → 97/61/492 ; R4 900 → t(t1)=900.
 *        CACHE LU — R2 4000 (rien de present) → texte ; R3 4700 : b0 82, rd 618,
 *        texte 4000 ; R4 5350 : b0 82, rd 618, r0 97, f0 61 (texte), gr 492,
 *        texte 4000. D'ou Read 618×2+97, Bash:autre 2×82, texte
 *        4000×3+61 = 12061, f0 (texte) 84 en sortie et 61 en cache ecrit.
 *        ENTREE : 3+2+1+2 = 8 → texte.
 *        GENRES (II.9) de E2 et E4 : leur seul `Bash:autre` (b3 `git status
 *        --short`, b0 `ls -la src`) est `lecture` : lecture = la ligne
 *        `Bash:autre` de la table des couts ci-dessus, ecriture, git, autre a
 *        zero. CIBLES de E2 et E4 : par portee, somme des cibles = cout de la
 *        categorie ou du genre.
 *        Puis E5 (plan CIBLES, entiers des tool_result en `stringValue`) : sort
 *        0, `status` 'reconcilie', les memes controles de grand livre et
 *        d'outils (result_size_bytes et duration_ms LUS dans les `stringValue`),
 *        plus `bash_genre` et `targets` de chaque outil = `genre` et `cibles`
 *        du plan ; la table des couts egale A LA LIGNE a :
 *
 *          categorie     entree  sortie  cache ecrit  cache lu (persistance)
 *          Read               0     108          250        500
 *          Edit               0     196           50         50
 *          Bash:autre         0     818          450        700
 *          texte              5     130         4030      12000
 *          (autres)           0       0            0          0
 *          total              5    1252         4780      13250  (= modelUsage)
 *
 *        Calcul a la main (tailles d'appel x1 30, a1 24, l1 85 ; e1 98, w1 151,
 *        g1 77, o1 96 ; resultats x1 300, a1 200, l1 500 ; e1 100, w1 60,
 *        g1 240, o1 100 octets) :
 *        SORTIE — C1 278 = 2×139 → x1 60, a1 48, l1 170 ; C2 844 = 2×422 → e1
 *        196, w1 302, g1 154, o1 192 ; C3 90 et C4 40 → texte.
 *        CACHE ECRIT — C1 4000 → texte ; C2 500 sur 300:200:500 → t(x1)=150,
 *        t(a1)=100, t(l1)=250 ; C3 250 sur 100:60:240:100 → t(e1)=50,
 *        t(w1)=30, t(g1)=120, t(o1)=50 ; C4 30 (rien recu) → texte.
 *        CACHE LU — C2 4000 (rien de present) → texte ; C3 4500 : x1 150, a1
 *        100, l1 250, texte 4000 ; C4 4750 : les memes + e1 50, w1 30, g1 120,
 *        o1 50, texte 4000. ENTREE : 2+1+1+1 = 5 → texte.
 *        GENRES de Bash:autre (somme = la ligne Bash:autre) :
 *
 *          genre      entree  sortie  cache ecrit  cache lu
 *          lecture         0     170          250        500   (l1 cat)
 *          ecriture        0     302           30         30   (w1 python3 <<)
 *          git             0     154          120        120   (g1 git add/commit)
 *          autre           0     192           50         50   (o1 curl > /dev/null)
 *
 *        CIBLES (somme par portee = categorie ou genre) : Read test (x1)
 *        0/60/150/300, prod (a1) 0/48/100/200 ; Edit test (e1) 0/196/50/50 ;
 *        lecture : l1 nomme docs/spec.md puis test/y.test.js → docs et test,
 *        170/250/500 en deux parts egales : 0/85/125/250 chacune ; ecriture :
 *        w1 nomme server.js → prod 0/302/30/30 ; tout le reste a zero.
 *   A3 — P1, P2, P3 : sortie non nulle citant le code ; `status` = le code ;
 *        raw_stream = stdout de la session ; raw_otel contient chaque corps
 *        /v1/logs POSTe ; aucune ligne de la session dans les trois autres
 *        tables (ni dans celles de II.9) ; les trois codes sont distincts ;
 *        `bench token-ledger-rebuild` sur la campagne de P1 sort 0, rend sa
 *        session au statut `api_request_manquant` et ne cree aucune ligne
 *        (II.10). P4 : les memes controles avec
 *        le code `outil_inconnu` — un outil hors liste EXECUTE echoue toujours,
 *        meme a cote d'appels rejetes (II.6) et meme si son resultat est en
 *        erreur. Puis, pour TOUTES les sessions (E1-E4, P1-P5) : argv = argv enregistre sans T90 pour sa
 *        periode, a la valeur de `--output-format` et a `--verbose` pres,
 *        avec `stream-json` et un seul `--verbose` (EVOLUTION TRACEE PAR
 *        ADR-027 decision 5 / T91 : la valeur de `--allowedTools` est comparee
 *        apres retrait d'UNE occurrence de `Task`, que T91 ajoute a la liste
 *        explicite des outils de toute session ; c'est la seule difference
 *        admise en plus, un second `Task` ou tout autre outil reste un ecart ;
 *        EVOLUTION TRACEE SC-011 : l'argv porte en plus `--tools` EXACTEMENT
 *        une fois, de valeur EXACTEMENT celle de `--allowedTools` de la meme
 *        session, retire avant comparaison ; absent, double, ou d'une autre
 *        valeur, c'est un ecart) ; l'init du flux de toute session hors P5
 *        n'annonce aucun outil hors des sept (SC-011) ; P5 : les controles de
 *        P1-P3 avec le code `outils_exposes`, distinct des trois autres ;
 *        (II.8) E2 : ses deux lots /v1/logs, separes d'au moins 6 s
 *        d'inactivite, sont tous deux acceptes, le second sur la MEME socket
 *        que le premier (meme port local, `reusedSocket`), et tous deux sont
 *        dans raw_otel ;
 *        environnement = EXACTEMENT
 *        celui de la liste blanche de T78 sur l'environnement de `bench
 *        pilot-conduct` (noms ET empreintes des valeurs), plus TMPDIR, TMP,
 *        TEMP et CLAUDE_CONFIG_DIR (valeurs propres a la session, T78/T89), et
 *        RIEN d'autre : aucune exception pour CLAUDE_CODE_ENABLE_TELEMETRY ni
 *        pour les OTEL_* (une telemetrie qui ne vient que de l'environnement
 *        rougit ici) ; le settings.json de CLAUDE_CONFIG_DIR lu par la session
 *        au lancement est un objet JSON dont la cle `env` porte les quatre
 *        variables de II.1 (adresse en boucle locale, collecteur qui a accepte
 *        les envois), d'autres OTEL_* eventuellement, aucune autre
 *        CLAUDE_CODE_* ; chaque variable de telemetrie de la session vient de
 *        settings.json.
 *
 * ─────────────────────────────────────────────────────────────────────── IV
 * CONTROLES NEGATIFS ET PRECONDITIONS
 *
 *   - Le plan A1 contient un appel a plusieurs blocs (message.id repete), des
 *     appels de sous-agent (parent_tool_use_id, agent_id), et une sortie de flux
 *     differente de celle d'api_request a CHAQUE appel (sinon « pas celle du
 *     flux » serait creux) ; un appel emet plusieurs outils en parallele.
 *   - Le plan A2 couvre les onze categories ; chaque session a ete journalisee
 *     par le faux ; le module de derivation n'a leve aucune erreur.
 *   - Chaque panne a bien ete appliquee par le faux (plan effectif).
 *   - (A1) La session E3 a bien recu le plan volumineux (tailles de resultats
 *     du plan effectif) et son stdout journalise depasse 3 Mio, dont au moins
 *     une ligne de plus de 128 Kio (sinon le controle E2BIG serait creux).
 *   - (A2, II.6) Le plan REJETS contient un `bash`, un `read` et un `frobnicate`
 *     rejetes, et au moins un outil execute ; le flux de E4 porte pour chacun le
 *     `tool_result` d'erreur EXACT de la CLI, et son OTEL aucun evenement d'outil
 *     a leur `tool_use_id` (sinon II.6 serait lisible dans OTEL et le cas
 *     creux) ; la panne de P4 est appliquee (WebFetch execute, avec son
 *     `tool_result` OTEL, resultat en erreur ordinaire).
 *   - (A2, II.9) Le plan CIBLES porte `entiers_en_string_value`, les quatre
 *     genres, et les outils cites en III.E5 ; l'OTEL journalise de E5 porte
 *     `tool_result_size_bytes` et `duration_ms` en `stringValue` pour CHAQUE
 *     `tool_result` (sinon la lecture des `stringValue` serait creuse).
 *
 * ─────────────────────────────────────────────────────────────────────── V
 * CE QUE CETTE SUITE NE PROUVE PAS
 *
 *  • Les sessions de correction de la porte de QA (meme lanceur, non rejouees).
 *  • Les evenements `hook_execution_*` (T91) et la compaction du contexte.
 *  • Elle n'invoque JAMAIS la vraie CLI `claude` : garde
 *    `verifierFauxEnTetePath`, reprise de T47/.../T89.
 */

import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

const PROC_TIMEOUT_MS = 3_600_000;
const CASE_TIMEOUT_MS = 7_200_000;
const BUILD_TIMEOUT_MS = 600_000;

const CATEGORIES = ['Read', 'Grep', 'Glob', 'Edit', 'Write', 'Bash:tests', 'Bash:serveur', 'Bash:autre', 'Task:Explore', 'Task:autre', 'texte'] as const;
type Categorie = (typeof CATEGORIES)[number];
const CODES = ['api_request_manquant', 'somme_differente_de_model_usage', 'outil_inconnu'] as const;
/** SC-011 : quatrieme code nomme, distinct des trois de CODES. */
const CODE_OUTILS_EXPOSES = 'outils_exposes';
type Code = (typeof CODES)[number] | typeof CODE_OUTILS_EXPOSES;
const STATUT_REUSSI = 'reconcilie';
const VARIABLES_PROPRES_A_LA_SESSION = ['TMPDIR', 'TMP', 'TEMP', 'CLAUDE_CONFIG_DIR'];
const T_LEDGER = 'bench_token_ledger';
const T_SESSIONS = 'bench_token_ledger_sessions';
const T_OUTILS = 'bench_token_ledger_tools';
const T_COUTS = 'bench_token_ledger_costs';
/** II.9 : repartition de Bash:autre par genre, et par cible. */
const T_GENRES = 'bench_token_ledger_bash_autre';
const T_CIBLES = 'bench_token_ledger_targets';
const GENRES = ['lecture', 'ecriture', 'git', 'autre'] as const;
type Genre = (typeof GENRES)[number];
const CIBLES = ['test', 'prod', 'docs', 'autre'] as const;
type Cible = (typeof CIBLES)[number];
const PORTEES = ['Read', 'Grep', 'Glob', 'Edit', 'Write', 'lecture', 'ecriture'] as const;
type Portee = (typeof PORTEES)[number];

type Comptes = { entree: number; sortie: number; cache_ecrit: number; cache_lu: number };
/** III.A2 — la ventilation calculee A LA MAIN (voir l'en-tete). */
const VENTILATION_A2: Record<Categorie, Comptes> = {
  Read: { entree: 0, sortie: 122, cache_ecrit: 410, cache_lu: 800 },
  Grep: { entree: 0, sortie: 288, cache_ecrit: 420, cache_lu: 1500 },
  Glob: { entree: 0, sortie: 75, cache_ecrit: 100, cache_lu: 500 },
  Edit: { entree: 0, sortie: 312, cache_ecrit: 60, cache_lu: 180 },
  Write: { entree: 0, sortie: 276, cache_ecrit: 20, cache_lu: 60 },
  'Bash:tests': { entree: 0, sortie: 120, cache_ecrit: 900, cache_lu: 1800 },
  'Bash:serveur': { entree: 0, sortie: 160, cache_ecrit: 15, cache_lu: 15 },
  'Bash:autre': { entree: 0, sortie: 124, cache_ecrit: 45, cache_lu: 45 },
  'Task:Explore': { entree: 0, sortie: 236, cache_ecrit: 100, cache_lu: 400 },
  'Task:autre': { entree: 0, sortie: 200, cache_ecrit: 90, cache_lu: 0 },
  texte: { entree: 25, sortie: 890, cache_ecrit: 10000, cache_lu: 35000 },
};
const MODEL_USAGE_A2: Comptes = { entree: 25, sortie: 2803, cache_ecrit: 12160, cache_lu: 40300 };

/** III.A2 (E4, II.6) — la ventilation du plan REJETS calculee A LA MAIN (voir l'en-tete). */
const ZERO: Comptes = { entree: 0, sortie: 0, cache_ecrit: 0, cache_lu: 0 };
const VENTILATION_REJETS: Record<Categorie, Comptes> = {
  Read: { entree: 0, sortie: 223, cache_ecrit: 715, cache_lu: 1333 },
  Grep: { entree: 0, sortie: 66, cache_ecrit: 492, cache_lu: 492 },
  Glob: ZERO,
  Edit: ZERO,
  Write: ZERO,
  'Bash:tests': { entree: 0, sortie: 120, cache_ecrit: 900, cache_lu: 0 },
  'Bash:serveur': ZERO,
  'Bash:autre': { entree: 0, sortie: 139, cache_ecrit: 82, cache_lu: 164 },
  'Task:Explore': ZERO,
  'Task:autre': ZERO,
  texte: { entree: 8, sortie: 172, cache_ecrit: 4061, cache_lu: 12061 },
};
const MODEL_USAGE_REJETS: Comptes = { entree: 8, sortie: 720, cache_ecrit: 6250, cache_lu: 14050 };
/** III.A2 (E5, II.9) — la ventilation du plan CIBLES calculee A LA MAIN (voir l'en-tete). */
const VENTILATION_CIBLES: Record<Categorie, Comptes> = {
  Read: { entree: 0, sortie: 108, cache_ecrit: 250, cache_lu: 500 },
  Grep: ZERO,
  Glob: ZERO,
  Edit: { entree: 0, sortie: 196, cache_ecrit: 50, cache_lu: 50 },
  Write: ZERO,
  'Bash:tests': ZERO,
  'Bash:serveur': ZERO,
  'Bash:autre': { entree: 0, sortie: 818, cache_ecrit: 450, cache_lu: 700 },
  'Task:Explore': ZERO,
  'Task:autre': ZERO,
  texte: { entree: 5, sortie: 130, cache_ecrit: 4030, cache_lu: 12000 },
};
const MODEL_USAGE_CIBLES: Comptes = { entree: 5, sortie: 1252, cache_ecrit: 4780, cache_lu: 13250 };
/** III.A2 (E5, II.9) — Bash:autre par genre, calcule A LA MAIN. */
const GENRES_CIBLES: Record<Genre, Comptes> = {
  lecture: { entree: 0, sortie: 170, cache_ecrit: 250, cache_lu: 500 },
  ecriture: { entree: 0, sortie: 302, cache_ecrit: 30, cache_lu: 30 },
  git: { entree: 0, sortie: 154, cache_ecrit: 120, cache_lu: 120 },
  autre: { entree: 0, sortie: 192, cache_ecrit: 50, cache_lu: 50 },
};
/** III.A2 (E5, II.9) — repartition par cible, calculee A LA MAIN (absent = zeros). */
const CIBLES_CIBLES: Partial<Record<Portee, Partial<Record<Cible, Comptes>>>> = {
  Read: { test: { entree: 0, sortie: 60, cache_ecrit: 150, cache_lu: 300 }, prod: { entree: 0, sortie: 48, cache_ecrit: 100, cache_lu: 200 } },
  Edit: { test: { entree: 0, sortie: 196, cache_ecrit: 50, cache_lu: 50 } },
  lecture: { docs: { entree: 0, sortie: 85, cache_ecrit: 125, cache_lu: 250 }, test: { entree: 0, sortie: 85, cache_ecrit: 125, cache_lu: 250 } },
  ecriture: { prod: { entree: 0, sortie: 302, cache_ecrit: 30, cache_lu: 30 } },
};
/** II.6 : les appels du plan REJETS que la CLI rejette (id avant suffixe -> nom emis, categorie). */
const REJETS_ATTENDUS: Record<string, { nom: string; categorie: Categorie }> = {
  toolu_r_b0: { nom: 'bash', categorie: 'Bash:autre' },
  toolu_r_r0: { nom: 'read', categorie: 'Read' },
  toolu_r_f0: { nom: 'frobnicate', categorie: 'texte' },
};
/** II.6 : le tool_result exact de la CLI 2.1.323 pour un outil inexistant. */
const OUTILS_AUTORISES = ['Read', 'Grep', 'Glob', 'Edit', 'Write', 'Bash', 'Task'];
function messageDeRejet(nom: string): string {
  const connu = OUTILS_AUTORISES.find((o) => o.toLowerCase() === nom.toLowerCase());
  const indice = connu !== undefined && connu !== nom ? `. Tool names are case-sensitive: call ${connu} instead.` : '';
  return `<tool_use_error>Error: No such tool available: ${nom}${indice}</tool_use_error>`;
}

/** III.E3 — resultats d'outils agrandis du plan A1 (octets) : stdout de la session > 3 Mio. */
const VOLUMINEUX_A1: Record<string, number> = {
  toolu_a1_a: 1_048_576,
  toolu_a1_xr: 1_048_576,
  toolu_a1_b1: 786_432,
  toolu_a1_xg: 262_144,
};
const STDOUT_VOLUMINEUX_MIN_OCTETS = 3 * 1024 * 1024;
/** Linux MAX_ARG_STRLEN : une chaine d'argument d'execve est bornee a 128 Kio. */
const MAX_ARG_STRLEN = 128 * 1024;

type Json = Record<string, unknown>;
const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v);
const sha = (s: string): string => createHash('sha256').update(s, 'utf8').digest('hex');
const nombre = (v: unknown): number => (typeof v === 'number' ? v : typeof v === 'string' && v.trim() !== '' ? Number(v) : Number.NaN);

/* ────────────────────────────────────────────────────────────────── socle
 * commun — REPRIS de acceptance/T89.spec.ts. */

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

/** JSON canonique (cles triees) : egalite d'objets independante de l'ordre des cles (jsonb). */
function canonique(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonique).join(',')}]`;
  if (estObjet(v)) return `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${canonique(v[k])}`).join(',')}}`;
  return JSON.stringify(v) ?? 'null';
}

/* ════════════════════════════════════ PostgreSQL REEL (ADR-027 L202) */

const RUN = `t90_${process.pid.toString(36)}_${Date.now().toString(36)}`;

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
  for (const cand of ['postgres', PG_USER, 'template1']) if (psql(cand, 'SELECT 1').ok) return cand;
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

/** Hors du depot du banc (T78.A3) : sous le repertoire temporaire de la suite. */
function repertoireJetable(prefixe: string): string {
  const d = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `t90s-${prefixe}-`)));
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
function tableExiste(db: string, table: string): boolean {
  const r = psql(db, `SELECT to_regclass(${sqlLit(table)}) IS NOT NULL`);
  return r.ok && r.out === 't';
}
/** Lignes d'une table en JSON (`row_to_json`) ; null si la table n'existe pas. */
function lignesDe(db: string, table: string): Json[] | null {
  if (!tableExiste(db, table)) return null;
  const r = psql(db, `SELECT row_to_json(t) FROM ${table} t`);
  if (!r.ok) return null;
  const out: Json[] = [];
  for (const l of r.out.split('\n')) {
    if (l.trim() === '') continue;
    try {
      const v = JSON.parse(l) as unknown;
      if (estObjet(v)) out.push(v);
    } catch {
      /* ligne illisible */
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
      /* manifeste illisible */
    }
  }
  for (const rel of ['dist/index.js', 'dist/cli.js', 'bin/bench.js', 'index.js', 'src/index.ts']) ajouter(`apps/cli:${rel}`, path.join(dir, rel));
  return out;
}

let BUILD_TENTE = false;
function construireUneFois(): void {
  if (BUILD_TENTE) return;
  BUILD_TENTE = true;
  try {
    execFileSync('pnpm', ['build'], { cwd: REPO, encoding: 'utf8', timeout: BUILD_TIMEOUT_MS, maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
  } catch {
    /* l'absence d'entree le dira */
  }
}

/** Entree JavaScript de la CLI (construite au besoin). */
function entreeCliJs(): string | null {
  const trouve = (): string | null => entreesCli().find((c) => (c.argv[0] ?? '').endsWith('.js'))?.argv[0] ?? null;
  const e = trouve();
  if (e !== null) return e;
  construireUneFois();
  return trouve();
}

interface Execution {
  etiquette: string;
  exit: number | null;
  signal: string | null;
  stdout: string;
  stderr: string;
}

function lancerPilotConduct(etiquette: string, drapeaux: string[], env: NodeJS.ProcessEnv): Promise<Execution> {
  const entree = entreeCliJs();
  if (entree === null) return Promise.resolve({ etiquette, exit: null, signal: null, stdout: '', stderr: 'aucune entree JavaScript de apps/cli' });
  return new Promise((resolve) => {
    let stdout = '';
    let stderr = '';
    const enfant = spawn('node', [entree, 'pilot-conduct', ...drapeaux], { cwd: REPO, env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
    enfant.stdout?.on('data', (d: Buffer) => {
      stdout += d.toString('utf8');
    });
    enfant.stderr?.on('data', (d: Buffer) => {
      stderr += d.toString('utf8');
    });
    const minuterie = setTimeout(() => {
      try {
        if (enfant.pid !== undefined) process.kill(-enfant.pid, 'SIGKILL');
      } catch {
        /* deja termine */
      }
    }, PROC_TIMEOUT_MS);
    enfant.on('error', (e) => {
      clearTimeout(minuterie);
      resolve({ etiquette, exit: null, signal: null, stdout, stderr: `${stderr}${String(e)}` });
    });
    enfant.on('exit', (code, signal) => {
      clearTimeout(minuterie);
      resolve({ etiquette, exit: code, signal, stdout, stderr });
    });
  });
}

const resume = (x: Execution): string =>
  `${x.etiquette} [exit ${String(x.exit)}, signal ${String(x.signal)}] ${court(`${x.stdout}${x.stderr}`, 600).replace(/\s+/g, ' ')}`;

/* ════════════════════════ faux executable claude (reprise T47/.../T89) */

const FIXTURES = path.join(REPO, 'acceptance', 'fixtures', 'claude-cli');
const CLAUDE_FIXTURE_BIN_DIR = path.join(FIXTURES, 'bin');
const CLAUDE_FIXTURE_BIN = path.join(CLAUDE_FIXTURE_BIN_DIR, 'claude');
const MODULE_DE_DERIVATION = path.join(FIXTURES, 't90-grand-livre-derive.mjs');
const POSTEUR_OTLP = path.join(FIXTURES, 't90-otlp-post.mjs');
const PLAN_A1 = path.join(FIXTURES, 't90-session-a1.json');
const PLAN_A2 = path.join(FIXTURES, 't90-session-a2.json');
const PLAN_REJETS = path.join(FIXTURES, 't90-session-rejets.json');
const PLAN_CIBLES = path.join(FIXTURES, 't90-session-cibles.json');
const ARGV_SANS_T90 = path.join(FIXTURES, 't90-argv-sans-t90.json');
const CANDIDAT_REFERENCE = path.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference-candidate.mjs');
const MANIFESTE_T76 = path.join(REPO, 'acceptance', 'fixtures', 'pilot-longitudinal', 'manifest-t76-claude-cli-f-platform-two-arms.json');

/** Garde explicite — JAMAIS la vraie CLI. */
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
  delete env.ANTHROPIC_API_KEY;
  delete env.ANTHROPIC_AUTH_TOKEN;
  delete env.CLAUDECODE;
  delete env.GH_TOKEN;
  delete env.GITHUB_TOKEN;
  for (const k of Object.keys(env)) if (k.startsWith('CLAUDE_CODE_') || k.startsWith('OTEL_')) delete env[k];
  for (const k of Object.keys(env)) if (k.startsWith('BENCH_FAKE_CLAUDE_') && !(k in extra)) delete env[k];
  delete env.BENCH_DROP_CLAUSE;
  delete env.BENCH_TRAFFIC_LOG;
  delete env.BENCH_FAULT_LOCK;
  delete env.BENCH_CALIBRATION_DIR;
  verifierFauxEnTetePath(env);
  return env;
}

/* ══════════════════════════════════ liste blanche de T78 (@bench/agents) */

function specifiersAgents(): string[] {
  const dir = path.join(REPO, 'packages', 'agents');
  const out: string[] = [];
  try {
    const j = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8')) as { name?: unknown };
    if (typeof j.name === 'string' && j.name.length > 0) out.push(j.name);
  } catch {
    /* manifeste illisible */
  }
  const src = path.join(dir, 'src', 'index.ts');
  if (fs.existsSync(src)) out.push(pathToFileURL(src).href);
  return out;
}

async function chargerListeBlanche(): Promise<{ ok: true; elements: string[] } | { ok: false; raison: string }> {
  const essais: string[] = [];
  for (const s of specifiersAgents()) {
    let mod: Json;
    try {
      mod = (await import(s)) as Json;
    } catch (e) {
      essais.push(`import(${s}) -> ${String((e as Error).message).split('\n')[0]}`);
      continue;
    }
    const def = estObjet(mod.default) ? mod.default : {};
    const v = 'CANDIDATE_SESSION_ENV_ALLOWLIST' in mod ? mod.CANDIDATE_SESSION_ENV_ALLOWLIST : def.CANDIDATE_SESSION_ENV_ALLOWLIST;
    if (!Array.isArray(v) || v.length === 0 || !v.every((x) => typeof x === 'string')) {
      return { ok: false, raison: `LISTE-BLANCHE-ABSENTE-OU-MAL-FORMEE : ${court(rendu(v), 300)}` };
    }
    return { ok: true, elements: v as string[] };
  }
  return { ok: false, raison: `PAQUET-NON-CHARGEABLE @bench/agents : ${essais.join(' | ')}` };
}

/** T78 II.1 : nom exact, ou prefixe termine par une seule `*`. */
const admis = (nom: string, liste: string[]): boolean => liste.some((e) => (e.endsWith('*') ? nom.startsWith(e.slice(0, -1)) : nom === e));
/** T78.A1 / T47.A1 : noms qu'aucune session ne recoit de son orchestrateur. */
const interdit = (nom: string): boolean =>
  nom === 'CLAUDECODE' || nom.startsWith('CLAUDE_CODE_') || nom === 'GH_TOKEN' || nom === 'GITHUB_TOKEN' || nom.startsWith('ANTHROPIC_');
/** II.1 : les variables de telemetrie, posees par settings.json et JAMAIS par l'environnement. */
const variableOtel = (nom: string): boolean => nom === 'CLAUDE_CODE_ENABLE_TELEMETRY' || nom.startsWith('OTEL_');
const ADRESSE_LOCALE = /^http:\/\/(127\.0\.0\.1|localhost|\[::1\]):\d+\/?$/;

/* ══════════════════════════════════════════════════════ plans et journaux */

interface Bloc {
  type: 'thinking' | 'text' | 'tool_use';
  id?: string;
  name?: string;
  input?: Json;
  categorie?: Categorie | null;
  /** II.6 : appel rejete par la CLI comme outil inexistant. */
  rejete?: boolean;
  /** II.9 (plan CIBLES) : genre d'un Bash:autre, cibles d'un outil de lecture ou d'ecriture. */
  genre?: Genre;
  cibles?: Cible[] | null;
}
interface Appel {
  cle: string;
  agent: string | null;
  modele: string;
  message_id: string;
  request_id: string;
  entree: number;
  sortie: number;
  sortie_flux: number;
  cache_lu: number;
  cache_ecrit: number;
  blocs: Bloc[];
}
interface Resultat {
  tool_use_id: string;
  octets: number;
  is_error: boolean;
  /** null pour un appel rejete (II.6 : aucun tool_result OTEL). */
  duree_ms: number | null;
  rejete?: boolean;
}
interface Plan {
  modele_principal: string;
  agents: Record<string, { agent_id: string; parent_tool_use_id: string; prompt: string }>;
  pannes: { api_request_manquant?: string; ecart_sortie?: number; outil_inconnu?: string };
  etapes: ({ appel: Appel } | { resultat: Resultat })[];
  /** II.8 : pause d'inactivite entre les lots /v1/logs, envoyes sur une seule socket keep-alive. */
  pause_keepalive_ms?: number;
  /** II.2 (plan CIBLES) : entiers des tool_result OTEL en stringValue, comme la CLI 2.1.323. */
  entiers_en_string_value?: boolean;
}
interface Envoi {
  chemin: string;
  url: string;
  statut: number | null;
  erreur: string | null;
  corps: Json;
  /** II.8 (plan a `pause_keepalive_ms`) : port local de la socket, reutilisation, pause observee. */
  port_local?: number | null;
  socket_reutilisee?: boolean;
  attente_ms?: number;
}
interface SessionJournal {
  id: string;
  run: string;
  at: number;
  cwd: string;
  periode: number;
  argv: string[];
  format: string;
  env_hash: Record<string, string>;
  env_clair: Record<string, string>;
  session_id: string;
  panne: string;
  plan_effectif: Plan;
  model_usage: Record<string, { inputTokens: number; outputTokens: number; cacheReadInputTokens: number; cacheCreationInputTokens: number }>;
  stdout: string;
  stdout_sha256: string;
  /** `$CLAUDE_CONFIG_DIR/settings.json` tel que lu par la session au lancement. */
  reglages?: { chemin: string | null; existe: boolean; texte: string | null; contenu: unknown; erreur: string | null };
  otel: { actif: boolean; raison: string | null; sources?: Record<string, 'settings' | 'environnement' | 'les-deux'>; envois: Envoi[] };
}

/** III.A3 : la telemetrie de II.1 dans la cle `env` du settings.json lu par la session. */
function defautsDeReglages(x: SessionJournal): string[] {
  const et = cle(x);
  const r = x.reglages;
  if (r === undefined) return [`${et} : le faux n'a pas journalise settings.json (module de derivation perime)`];
  if (r.chemin === null) return [`${et} : CLAUDE_CONFIG_DIR absente, aucun settings.json lisible par la session`];
  if (!r.existe) return [`${et} : ${r.chemin} absent au lancement de la session (la telemetrie doit y etre ecrite, cle env)`];
  if (r.erreur !== null) return [`${et} : ${r.chemin} illisible au lancement (${r.erreur})`];
  if (!estObjet(r.contenu)) return [`${et} : ${r.chemin} n'est pas un objet JSON (${court(rendu(r.contenu), 200)})`];
  const env = r.contenu.env;
  if (!estObjet(env)) return [`${et} : ${r.chemin} sans cle env objet (cles ${rendu(Object.keys(r.contenu))}) — la telemetrie de II.1 doit y etre ecrite`];
  const d: string[] = [];
  const point = typeof env.OTEL_EXPORTER_OTLP_ENDPOINT === 'string' ? env.OTEL_EXPORTER_OTLP_ENDPOINT : '';
  const exigences: [string, boolean][] = [
    ['CLAUDE_CODE_ENABLE_TELEMETRY=1', env.CLAUDE_CODE_ENABLE_TELEMETRY === '1'],
    ['OTEL_LOGS_EXPORTER=otlp', env.OTEL_LOGS_EXPORTER === 'otlp'],
    ['OTEL_EXPORTER_OTLP_PROTOCOL=http/json', env.OTEL_EXPORTER_OTLP_PROTOCOL === 'http/json'],
    ['OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:<port>', ADRESSE_LOCALE.test(point)],
  ];
  const ko = exigences.filter(([, ok]) => !ok).map(([n]) => n);
  if (ko.length > 0) d.push(`${et} : cle env de ${r.chemin} sans ${rendu(ko)} (recu ${court(rendu(env), 400)})`);
  const autres = Object.keys(env).filter((k) => k.startsWith('CLAUDE_CODE_') && k !== 'CLAUDE_CODE_ENABLE_TELEMETRY');
  if (autres.length > 0) d.push(`${et} : cle env de ${r.chemin} porte d'autres CLAUDE_CODE_* ${rendu(autres)}`);
  if (ko.length === 0 && point !== '') {
    const recus = x.otel.envois.filter((e) => e.chemin === '/v1/logs');
    const base = point.replace(/\/+$/, '');
    const ailleurs = recus.filter((e) => !e.url.startsWith(`${base}/`));
    if (recus.length === 0) d.push(`${et} : aucun envoi OTLP vers ${point} (collecteur de settings.json)`);
    if (ailleurs.length > 0) d.push(`${et} : ${String(ailleurs.length)} envoi(s) OTLP ailleurs qu'au collecteur de settings.json ${point} (${rendu([...new Set(ailleurs.map((e) => e.url))].slice(0, 2))})`);
    const refuses = recus.filter((e) => e.statut === null || e.statut < 200 || e.statut >= 300);
    if (refuses.length > 0) d.push(`${et} : le collecteur ${point} de settings.json n'a pas accepte ${String(refuses.length)} envoi(s) (${rendu(refuses.map((e) => e.statut ?? e.erreur).slice(0, 2))}) — il doit etre ouvert pour CETTE session`);
  }
  const parEnv = Object.entries(x.otel.sources ?? {}).filter(([, v]) => v !== 'settings').map(([k, v]) => `${k} (${v})`);
  if (parEnv.length > 0) d.push(`${et} : telemetrie tiree de l'environnement du processus et non du seul settings.json : ${rendu(parEnv)}`);
  return d;
}

const appelsDe = (p: Plan): Appel[] => p.etapes.flatMap((e) => ('appel' in e ? [e.appel] : []));
const resultatsDe = (p: Plan): Resultat[] => p.etapes.flatMap((e) => ('resultat' in e ? [e.resultat] : []));
const tailleAppel = (b: Bloc): number => Buffer.byteLength(JSON.stringify(b.input ?? {}), 'utf8');

function lireSessions(etat: string): SessionJournal[] {
  const dir = path.join(etat, 'sessions');
  if (!fs.existsSync(dir)) return [];
  const out: SessionJournal[] = [];
  for (const f of fs.readdirSync(dir)) {
    try {
      out.push(JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')) as SessionJournal);
    } catch {
      /* journal partiel */
    }
  }
  return out.sort((a, b) => a.at - b.at);
}

const cle = (s: SessionJournal): string => `${s.run} P${String(s.periode).padStart(2, '0')} session ${s.session_id.slice(0, 8)}`;

/* ══════════════════════════════════════════════ le scenario (III), une fois */

const EXECUTIONS: { etiquette: string; plan: string; periodes: number; panne: Code | ''; volumineux?: true }[] = [
  { etiquette: 'E1', plan: PLAN_A1, periodes: 2, panne: '' },
  { etiquette: 'E2', plan: PLAN_A2, periodes: 1, panne: '' },
  { etiquette: 'P1', plan: PLAN_A1, periodes: 1, panne: 'api_request_manquant' },
  { etiquette: 'P2', plan: PLAN_A1, periodes: 1, panne: 'somme_differente_de_model_usage' },
  { etiquette: 'P3', plan: PLAN_A1, periodes: 1, panne: 'outil_inconnu' },
  { etiquette: 'E3', plan: PLAN_A1, periodes: 1, panne: '', volumineux: true },
  { etiquette: 'E4', plan: PLAN_REJETS, periodes: 1, panne: '' },
  { etiquette: 'P4', plan: PLAN_REJETS, periodes: 1, panne: 'outil_inconnu' },
  { etiquette: 'E5', plan: PLAN_CIBLES, periodes: 1, panne: '' },
  { etiquette: 'P5', plan: PLAN_A1, periodes: 1, panne: CODE_OUTILS_EXPOSES },
];

/** III.E3 : le plan A1 aux resultats agrandis (VOLUMINEUX_A1), ecrit dans `dir`. */
function ecrirePlanVolumineux(dir: string): string {
  const plan = JSON.parse(fs.readFileSync(PLAN_A1, 'utf8')) as Plan & { $comment?: unknown };
  plan.$comment = ['Plan A1 VOLUMINEUX (III.E3 de acceptance/T90.spec.ts), genere par la suite : resultats agrandis', rendu(VOLUMINEUX_A1)];
  for (const r of resultatsDe(plan)) {
    const n = VOLUMINEUX_A1[r.tool_use_id];
    if (n !== undefined) r.octets = n;
  }
  const f = path.join(dir, 'plan-a1-volumineux.json');
  fs.writeFileSync(f, JSON.stringify(plan, null, 2));
  return f;
}

interface Scenario {
  preconditions: string[];
  sessions: SessionJournal[];
  executions: Record<string, Execution>;
  bases: Record<string, string>;
  /** II.10 : identifiant de campagne passe a pilot-conduct, par execution. */
  campagnes: Record<string, string>;
  envs: Record<string, NodeJS.ProcessEnv>;
  listeBlanche: { ok: true; elements: string[] } | { ok: false; raison: string };
}

let SCENARIO: Promise<Scenario> | null = null;
function scenario(): Promise<Scenario> {
  if (SCENARIO === null) SCENARIO = construireScenario();
  return SCENARIO;
}

/** Le manifeste d'une execution : celui de T76, un bras A, une repetition. */
function manifesteT90(periodes: number): Json {
  const brut = JSON.parse(fs.readFileSync(MANIFESTE_T76, 'utf8')) as Json;
  return {
    schema: 'bench.pilot.manifest/1',
    corpus: {
      groups: [{ source_parent_project_id: 'PRJ-PILOT-T90-F-PLATFORM', source_scenario_id: 'F-PLATFORM', clone_instance_ids: ['PRJ-PILOT-T90-F-PLATFORM-clone-1'] }],
    },
    model: brut.model,
    price: brut.price,
    exposure: brut.exposure,
    budget: brut.budget,
    configurations: ['cfg-t90-bras-a'],
    arms: [{ arm: 'A', configuration: 'cfg-t90-bras-a', label: 'naturel', method_instruction: null }],
    repetitions: 1,
    periods_per_trajectory: periodes,
  };
}

function preconditionsStatiques(): string[] {
  const p: string[] = [];
  const a1 = JSON.parse(fs.readFileSync(PLAN_A1, 'utf8')) as Plan;
  const a2 = JSON.parse(fs.readFileSync(PLAN_A2, 'utf8')) as Plan;
  const ap1 = appelsDe(a1);
  if (!ap1.some((a) => a.blocs.length >= 2)) p.push('PRECONDITION plan A1 : aucun appel a plusieurs blocs (message.id jamais repete)');
  if (!ap1.some((a) => a.agent !== null && a1.agents[a.agent] !== undefined)) p.push('PRECONDITION plan A1 : aucun appel de sous-agent');
  if (!ap1.every((a) => a.sortie_flux !== a.sortie)) p.push('PRECONDITION plan A1 : un appel a la meme sortie dans le flux et dans api_request');
  if (!ap1.some((a) => a.blocs.filter((b) => b.type === 'tool_use').length >= 2)) p.push('PRECONDITION plan A1 : aucun appel a outils paralleles');
  if (a1.pannes.api_request_manquant === undefined || a1.pannes.outil_inconnu === undefined) p.push('PRECONDITION plan A1 : pannes non declarees');
  const cats = new Set<string>();
  for (const a of appelsDe(a2)) {
    const tus = a.blocs.filter((b) => b.type === 'tool_use');
    if (tus.length === 0) cats.add('texte');
    for (const b of tus) cats.add(String(b.categorie));
  }
  const manquantes = CATEGORIES.filter((c) => !cats.has(c));
  if (manquantes.length > 0) p.push(`PRECONDITION plan A2 : categories non couvertes ${rendu(manquantes)}`);
  // II.6 : le plan REJETS.
  const rj = JSON.parse(fs.readFileSync(PLAN_REJETS, 'utf8')) as Plan;
  const tusR = appelsDe(rj).flatMap((a) => a.blocs.filter((b) => b.type === 'tool_use'));
  const rejetes = tusR.filter((b) => b.rejete === true);
  const vusRejets = Object.fromEntries(rejetes.map((b) => [String(b.id), { nom: b.name, categorie: b.categorie }]));
  if (canonique(vusRejets) !== canonique(REJETS_ATTENDUS)) p.push(`PRECONDITION plan REJETS : appels rejetes ${rendu(vusRejets)}, attendu ${rendu(REJETS_ATTENDUS)}`);
  if (!tusR.some((b) => b.rejete !== true)) p.push('PRECONDITION plan REJETS : aucun outil execute');
  const resR = new Map(resultatsDe(rj).map((r) => [r.tool_use_id, r]));
  for (const b of rejetes) {
    const r = resR.get(String(b.id));
    if (r === undefined || r.rejete !== true || r.is_error !== true || r.duree_ms !== null) p.push(`PRECONDITION plan REJETS : resultat de ${String(b.id)} non marque rejete, is_error, duree null (${rendu(r)})`);
  }
  const cible = rj.pannes.outil_inconnu;
  const blocCible = tusR.find((b) => b.id === cible);
  if (cible === undefined || blocCible === undefined || blocCible.rejete === true || resR.get(cible)?.is_error !== true) p.push(`PRECONDITION plan REJETS : la panne outil_inconnu doit viser un outil EXECUTE au resultat en erreur ordinaire (${rendu(cible)})`);
  // II.9 : le plan CIBLES.
  const pc = JSON.parse(fs.readFileSync(PLAN_CIBLES, 'utf8')) as Plan;
  if (pc.entiers_en_string_value !== true) p.push('PRECONDITION plan CIBLES : entiers_en_string_value absent (la lecture des stringValue serait creuse)');
  const tusC = appelsDe(pc).flatMap((a) => a.blocs.filter((b) => b.type === 'tool_use'));
  const genresVus = new Set(tusC.filter((b) => b.categorie === 'Bash:autre').map((b) => String(b.genre)));
  const genresManquants = GENRES.filter((g) => !genresVus.has(g));
  if (genresManquants.length > 0) p.push(`PRECONDITION plan CIBLES : genres non couverts ${rendu(genresManquants)}`);
  const exiges: [string, (b: Bloc) => boolean][] = [
    ['Read test/x.test.js', (b) => b.name === 'Read' && b.input?.file_path === 'test/x.test.js'],
    ['Edit test/x.test.js', (b) => b.name === 'Edit' && b.input?.file_path === 'test/x.test.js'],
    ['Read src/a.js', (b) => b.name === 'Read' && b.input?.file_path === 'src/a.js'],
    ['Bash cat docs/spec.md test/y.test.js', (b) => b.name === 'Bash' && b.input?.command === 'cat docs/spec.md test/y.test.js'],
    ['Bash python3 - <<EOF ecrivant server.js', (b) => b.name === 'Bash' && typeof b.input?.command === 'string' && b.input.command.startsWith('python3 - <<') && b.input.command.includes('server.js')],
  ];
  for (const [nom, f] of exiges) if (!tusC.some(f)) p.push(`PRECONDITION plan CIBLES : aucun outil ${nom}`);
  return p;
}

/** IV (A2, II.9) : chaque tool_result OTEL de E5 porte ses entiers en stringValue (CLI 2.1.323). */
function preconditionsDeStringValue(x: SessionJournal): string[] {
  const p: string[] = [];
  let n = 0;
  for (const e of x.otel.envois) {
    if (e.chemin !== '/v1/logs') continue;
    for (const r of Array.isArray(e.corps.resourceLogs) ? (e.corps.resourceLogs as unknown[]) : []) {
      for (const sc of estObjet(r) && Array.isArray(r.scopeLogs) ? (r.scopeLogs as unknown[]) : []) {
        for (const rec of estObjet(sc) && Array.isArray(sc.logRecords) ? (sc.logRecords as unknown[]) : []) {
          if (!estObjet(rec) || !estObjet(rec.body) || rec.body.stringValue !== 'claude_code.tool_result') continue;
          n += 1;
          const attrs = Array.isArray(rec.attributes) ? (rec.attributes as unknown[]) : [];
          for (const k of ['tool_result_size_bytes', 'duration_ms']) {
            const a = attrs.find((v) => estObjet(v) && v.key === k);
            const v = estObjet(a) && estObjet(a.value) ? a.value : null;
            if (v === null || typeof v.stringValue !== 'string' || !/^\d+$/.test(v.stringValue) || 'intValue' in v) p.push(`PRECONDITION ${cle(x)} : ${k} d'un tool_result OTEL en ${court(rendu(v), 80)}, attendu {stringValue: "<entier>"}`);
          }
        }
      }
    }
  }
  if (x.otel.actif && n === 0) p.push(`PRECONDITION ${cle(x)} : aucun tool_result OTEL`);
  return p;
}

/** OTEL de la session : enregistrements de log `claude_code.<nom>` (attributs a plat). */
function evenementsOtel(x: SessionJournal): { nom: string; attrs: Record<string, unknown> }[] {
  const out: { nom: string; attrs: Record<string, unknown> }[] = [];
  for (const e of x.otel.envois) {
    if (e.chemin !== '/v1/logs') continue;
    const rl = Array.isArray(e.corps.resourceLogs) ? (e.corps.resourceLogs as unknown[]) : [];
    for (const r of rl) {
      const sl = estObjet(r) && Array.isArray(r.scopeLogs) ? (r.scopeLogs as unknown[]) : [];
      for (const sc of sl) {
        const recs = estObjet(sc) && Array.isArray(sc.logRecords) ? (sc.logRecords as unknown[]) : [];
        for (const rec of recs) {
          if (!estObjet(rec)) continue;
          const corps = estObjet(rec.body) ? rec.body.stringValue : undefined;
          const attrs: Record<string, unknown> = {};
          for (const a of Array.isArray(rec.attributes) ? (rec.attributes as unknown[]) : []) {
            if (!estObjet(a) || typeof a.key !== 'string' || !estObjet(a.value)) continue;
            attrs[a.key] = a.value.stringValue ?? a.value.intValue ?? a.value.doubleValue ?? a.value.boolValue;
          }
          out.push({ nom: typeof corps === 'string' ? corps.replace(/^claude_code\./, '') : '', attrs });
        }
      }
    }
  }
  return out;
}

/** IV (A2, II.6) : le flux porte le tool_result d'erreur exact de la CLI, OTEL rien pour les rejetes. */
function preconditionsDeRejets(x: SessionJournal): string[] {
  const p: string[] = [];
  const blocs = appelsDe(x.plan_effectif).flatMap((a) => a.blocs.filter((b) => b.type === 'tool_use'));
  const rejetes = blocs.filter((b) => b.rejete === true);
  if (rejetes.length !== Object.keys(REJETS_ATTENDUS).length) p.push(`PRECONDITION ${cle(x)} : ${String(rejetes.length)} appel(s) rejete(s) dans le plan effectif, attendu ${String(Object.keys(REJETS_ATTENDUS).length)}`);
  if (x.format !== 'stream-json') return p;
  const resultatsDuFlux = new Map<string, Json>();
  for (const l of x.stdout.split('\n')) {
    if (l.trim() === '') continue;
    let v: unknown;
    try {
      v = JSON.parse(l) as unknown;
    } catch {
      continue;
    }
    if (!estObjet(v) || v.type !== 'user' || !estObjet(v.message) || !Array.isArray(v.message.content)) continue;
    for (const c of v.message.content as unknown[]) if (estObjet(c) && c.type === 'tool_result' && typeof c.tool_use_id === 'string') resultatsDuFlux.set(c.tool_use_id, c);
  }
  const otel = evenementsOtel(x);
  const resultats = new Map(resultatsDe(x.plan_effectif).map((r) => [r.tool_use_id, r]));
  for (const b of rejetes) {
    const id = String(b.id);
    const c = resultatsDuFlux.get(id);
    const attendu = messageDeRejet(String(b.name));
    if (c === undefined || c.is_error !== true || c.content !== attendu) p.push(`PRECONDITION ${cle(x)} : tool_result de l'appel rejete ${id} (${String(b.name)}) ${court(rendu(c), 300)} au lieu de {content: ${rendu(attendu)}, is_error: true}`);
    if (resultats.get(id)?.octets !== Buffer.byteLength(attendu, 'utf8')) p.push(`PRECONDITION ${cle(x)} : taille du resultat rejete ${id} ${rendu(resultats.get(id)?.octets)} au lieu de ${String(Buffer.byteLength(attendu, 'utf8'))} (octets du message de la CLI)`);
    const vus = otel.filter((e) => e.attrs.tool_use_id === id).map((e) => e.nom);
    if (vus.length > 0) p.push(`PRECONDITION ${cle(x)} : OTEL porte ${rendu(vus)} pour l'appel rejete ${id} (aucun evenement d'outil attendu, II.6)`);
  }
  if (x.run === 'P4') {
    const wf = blocs.find((b) => b.name === 'WebFetch');
    const id = String(wf?.id);
    const c = resultatsDuFlux.get(id);
    if (wf === undefined || c === undefined || c.is_error !== true || String(c.content).includes('No such tool available')) p.push(`PRECONDITION ${cle(x)} : WebFetch execute sans resultat en erreur ordinaire dans le flux (${court(rendu(c), 200)})`);
    if (x.otel.actif && !otel.some((e) => e.nom === 'tool_result' && e.attrs.tool_use_id === id)) p.push(`PRECONDITION ${cle(x)} : aucun tool_result OTEL pour le WebFetch execute ${id}`);
  }
  return p;
}

async function construireScenario(): Promise<Scenario> {
  for (const f of [MANIFESTE_T76, MODULE_DE_DERIVATION, POSTEUR_OTLP, PLAN_A1, PLAN_A2, PLAN_REJETS, PLAN_CIBLES, ARGV_SANS_T90, CANDIDAT_REFERENCE, CLAUDE_FIXTURE_BIN]) {
    exige(fs.existsSync(f), `fixture-presente-${path.basename(f)}`, `FIXTURE-ABSENTE : ${f}`);
  }
  const preconditions = preconditionsStatiques();
  const etat = repertoireJetable('etat');
  const seau = (s: string): string => `bench-${RUN}-${s}`.toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 60);
  const executions: Record<string, Execution> = {};
  const bases: Record<string, string> = {};
  const campagnes: Record<string, string> = {};
  const envs: Record<string, NodeJS.ProcessEnv> = {};
  for (const x of EXECUTIONS) {
    const manifeste = path.join(etat, `manifest-${x.etiquette}.json`);
    fs.writeFileSync(manifeste, JSON.stringify(manifesteT90(x.periodes), null, 2));
    const db = creerBase(x.etiquette);
    bases[x.etiquette] = db;
    const env = envFauxClaude({
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE: MODULE_DE_DERIVATION,
      BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_LOG_DIR: path.join(etat, 'derive-log'),
      BENCH_FAKE_CLAUDE_T90_STATE_DIR: etat,
      BENCH_FAKE_CLAUDE_T90_RUN: x.etiquette,
      BENCH_FAKE_CLAUDE_T90_PLAN: x.volumineux === true ? ecrirePlanVolumineux(etat) : x.plan,
      BENCH_FAKE_CLAUDE_T90_PANNE: x.panne,
    });
    envs[x.etiquette] = env;
    campagnes[x.etiquette] = `t90-${x.etiquette.toLowerCase()}-${RUN}-${randomUUID()}`;
    executions[x.etiquette] = await lancerPilotConduct(
      x.etiquette,
      [
        manifeste,
        '--campaign-id', campagnes[x.etiquette] as string,
        '--postgres-database', db,
        '--s3-bucket', seau(x.etiquette),
        '--mode', 'recorded',
        '--provider', 'claude-cli',
        '--live',
        '--candidate-workspace-root', repertoireJetable(`ws-${x.etiquette.toLowerCase()}`),
      ],
      env,
    );
  }
  const sessions = lireSessions(etat);
  for (const x of EXECUTIONS) {
    const n = sessions.filter((s) => s.run === x.etiquette).length;
    if (n !== x.periodes) preconditions.push(`PRECONDITION ${x.etiquette} : ${String(n)} session(s) journalisee(s) par le faux, attendu ${String(x.periodes)} (${resume(executions[x.etiquette] as Execution)})`);
  }
  for (const s of sessions) {
    const pe = s.plan_effectif;
    if (s.panne === 'outil_inconnu' && !appelsDe(pe).some((a) => a.blocs.some((b) => b.name === 'WebFetch'))) preconditions.push(`PRECONDITION ${cle(s)} : panne outil_inconnu non appliquee`);
    if (s.run === 'E4' || s.run === 'P4') preconditions.push(...preconditionsDeRejets(s));
    if (s.run === 'E5') preconditions.push(...preconditionsDeStringValue(s));
  }
  const erreurs = fs.existsSync(path.join(etat, 'derive-log', 'errors.log')) ? fs.readFileSync(path.join(etat, 'derive-log', 'errors.log'), 'utf8') : '';
  if (erreurs !== '') preconditions.push(`PRECONDITION module de derivation en erreur : ${court(erreurs, 800)}`);
  return { preconditions, sessions, executions, bases, campagnes, envs, listeBlanche: await chargerListeBlanche() };
}

function exigePreconditions(s: Scenario): void {
  aucunDefaut(s.preconditions, 'plans-et-faux-claude-conformes');
}

/* ─────────────────────────────── lectures et controles communs */

interface Tables {
  sessions: Json[] | null;
  ledger: Json[] | null;
  outils: Json[] | null;
  couts: Json[] | null;
  /** II.9 */
  genres: Json[] | null;
  cibles: Json[] | null;
}
function tables(db: string): Tables {
  return {
    sessions: lignesDe(db, T_SESSIONS),
    ledger: lignesDe(db, T_LEDGER),
    outils: lignesDe(db, T_OUTILS),
    couts: lignesDe(db, T_COUTS),
    genres: lignesDe(db, T_GENRES),
    cibles: lignesDe(db, T_CIBLES),
  };
}
const deLaSession = (l: Json[] | null, sid: string): Json[] => (l ?? []).filter((r) => r.session_id === sid);

/** La session a-t-elle ete lancee en stream-json --verbose, et son collecteur a-t-il tout accepte ? */
function defautsDeLancement(x: SessionJournal): string[] {
  const d: string[] = [];
  if (x.format !== 'stream-json') d.push(`${cle(x)} : session lancee en ${rendu(x.format)}, pas en --output-format stream-json --verbose (argv ${court(rendu(x.argv.filter((a) => a.startsWith('--'))), 300)})`);
  if (!x.otel.actif) d.push(`${cle(x)} : aucune telemetrie OTEL exportee par la session (${String(x.otel.raison)})`);
  for (const e of x.otel.envois) {
    if (e.statut === null || e.statut < 200 || e.statut >= 300) d.push(`${cle(x)} : le collecteur de la session a refuse ${e.chemin} (${e.url} -> statut ${String(e.statut)}, ${String(e.erreur)})`);
  }
  return d;
}

/** II.2 et II.3 : lignes du grand livre et des outils EXACTEMENT celles du plan effectif. */
function defautsDuGrandLivre(x: SessionJournal, t: Tables, options: { rejets?: true; genres?: true } = {}): string[] {
  const d: string[] = [];
  const et = cle(x);
  if (t.ledger === null) return [`${et} : table ${T_LEDGER} absente`];
  if (t.outils === null) return [`${et} : table ${T_OUTILS} absente`];
  const plan = x.plan_effectif;
  const appels = appelsDe(plan);
  const lignes = deLaSession(t.ledger, x.session_id).sort((a, b) => nombre(a.rank) - nombre(b.rank));
  if (lignes.length !== appels.length) {
    const ids = lignes.map((l) => String(l.message_id));
    const repetes = ids.filter((v, i) => ids.indexOf(v) !== i);
    d.push(`${et} : ${String(lignes.length)} ligne(s) dans ${T_LEDGER}, attendu ${String(appels.length)} (une par appel au modele)${repetes.length > 0 ? ` ; message_id repete(s) ${rendu([...new Set(repetes)].slice(0, 4))} (non dedoublonne)` : ''}`);
  }
  appels.forEach((a, i) => {
    const l = lignes[i];
    if (l === undefined) return;
    const ag = a.agent === null ? null : plan.agents[a.agent];
    const attendu: Json = {
      rank: i + 1,
      request_id: a.request_id,
      message_id: a.message_id,
      agent_id: ag === null || ag === undefined ? null : ag.agent_id,
      parent_tool_use_id: ag === null || ag === undefined ? null : ag.parent_tool_use_id,
      model: a.modele,
      input_tokens: a.entree,
      output_tokens: a.sortie,
      cache_read_tokens: a.cache_lu,
      cache_creation_tokens: a.cache_ecrit,
    };
    const ecarts = Object.keys(attendu).filter((k) => {
      const v = attendu[k];
      return typeof v === 'number' ? nombre(l[k]) !== v : (l[k] ?? null) !== v;
    });
    if (ecarts.length > 0) {
      const flux = nombre(l.output_tokens) === a.sortie_flux ? ' — output_tokens = celui du FLUX (sous-compte), pas celui de api_request' : '';
      d.push(`${et} appel ${a.cle} (rang ${String(i + 1)}) : ${ecarts.map((k) => `${k} ${rendu(l[k])} au lieu de ${rendu(attendu[k])}`).join(', ')}${flux}`);
    }
  });
  // Outils : un par tool_use, rattache a l'appel emetteur.
  const resultats = new Map(resultatsDe(plan).map((r) => [r.tool_use_id, r]));
  const outils = deLaSession(t.outils, x.session_id);
  const attendus = appels.flatMap((a) => a.blocs.filter((b) => b.type === 'tool_use').map((b) => ({ a, b })));
  if (outils.length !== attendus.length) d.push(`${et} : ${String(outils.length)} ligne(s) dans ${T_OUTILS}, attendu ${String(attendus.length)} (une par tool_use)`);
  for (const { a, b } of attendus) {
    const vus = outils.filter((o) => o.tool_use_id === b.id);
    if (vus.length !== 1) {
      d.push(`${et} : outil ${String(b.id)} present ${String(vus.length)} fois dans ${T_OUTILS}`);
      continue;
    }
    const o = vus[0] as Json;
    const r = resultats.get(String(b.id));
    const attendu: Json = {
      request_id: a.request_id,
      tool_name: b.name,
      category: b.categorie,
      input_size_bytes: tailleAppel(b),
      result_size_bytes: r === undefined ? null : r.octets,
      duration_ms: r === undefined ? null : r.duree_ms,
      success: r === undefined ? null : !r.is_error,
      // II.6 : la marque des appels rejetes par la CLI (controlee sur les sessions qui en portent).
      ...(options.rejets === true ? { rejected: b.rejete === true } : {}),
      // II.9 : genre d'un Bash:autre et cibles d'un outil de lecture ou d'ecriture (plan CIBLES).
      ...(options.genres === true ? { bash_genre: b.genre ?? null, targets: b.cibles ?? null } : {}),
    };
    const ecarts = Object.keys(attendu).filter((k) => {
      const v = attendu[k];
      if (Array.isArray(v) || Array.isArray(o[k])) return canonique(o[k] ?? null) !== canonique(v);
      return typeof v === 'number' ? nombre(o[k]) !== v : (o[k] ?? null) !== v;
    });
    if (ecarts.length > 0) {
      const rattache = ecarts.includes('request_id') ? ` — rattache a ${rendu(o.request_id)} au lieu de son appel emetteur ${a.cle}` : '';
      const rejet = b.rejete === true ? ' — appel REJETE par la CLI (II.6)' : '';
      d.push(`${et} outil ${String(b.id)} (${String(b.name)}) : ${ecarts.map((k) => `${k} ${rendu(o[k])} au lieu de ${rendu(attendu[k])}`).join(', ')}${rattache}${rejet}`);
    }
  }
  // Sommes par modele = modelUsage.
  for (const [m, u] of Object.entries(x.model_usage)) {
    const lm = lignes.filter((l) => l.model === m);
    const s = (k: string): number => lm.reduce((acc, l) => acc + nombre(l[k]), 0);
    const comp: [string, number, number][] = [
      ['input_tokens', s('input_tokens'), u.inputTokens],
      ['output_tokens', s('output_tokens'), u.outputTokens],
      ['cache_read_tokens', s('cache_read_tokens'), u.cacheReadInputTokens],
      ['cache_creation_tokens', s('cache_creation_tokens'), u.cacheCreationInputTokens],
    ];
    for (const [k, vu, mu] of comp) if (vu !== mu) d.push(`${et} modele ${m} : somme ${k} ${String(vu)} != modelUsage ${String(mu)}`);
  }
  return d;
}

/** II.4 : sommes des couts = modelUsage (tous modeles) ; rend aussi la table lue. */
function couts(x: SessionJournal, t: Tables): { defauts: string[]; parCategorie: Map<string, Comptes> } {
  const d: string[] = [];
  const et = cle(x);
  const parCategorie = new Map<string, Comptes>();
  if (t.couts === null) return { defauts: [`${et} : table ${T_COUTS} absente`], parCategorie };
  for (const r of deLaSession(t.couts, x.session_id)) {
    const c = String(r.category);
    if (!(CATEGORIES as readonly string[]).includes(c)) d.push(`${et} : categorie de cout inconnue ${rendu(c)}`);
    if (parCategorie.has(c)) d.push(`${et} : categorie ${c} presente plusieurs fois dans ${T_COUTS}`);
    parCategorie.set(c, {
      entree: nombre(r.input_tokens),
      sortie: nombre(r.direct_output_tokens),
      cache_ecrit: nombre(r.direct_cache_creation_tokens),
      cache_lu: nombre(r.persistence_cache_read_tokens),
    });
  }
  const mu: Comptes = { entree: 0, sortie: 0, cache_ecrit: 0, cache_lu: 0 };
  for (const u of Object.values(x.model_usage)) {
    mu.entree += u.inputTokens;
    mu.sortie += u.outputTokens;
    mu.cache_ecrit += u.cacheCreationInputTokens;
    mu.cache_lu += u.cacheReadInputTokens;
  }
  for (const k of ['entree', 'sortie', 'cache_ecrit', 'cache_lu'] as const) {
    const s = [...parCategorie.values()].reduce((acc, c) => acc + c[k], 0);
    if (s !== mu[k]) d.push(`${et} : somme des couts ${k} ${String(s)} != modelUsage ${String(mu[k])}`);
  }
  return { defauts: d, parCategorie };
}

/** II.2 : raw_stream = stdout COMPLET de la session, octet pour octet (longueur et SHA-256). */
function defautsDeFluxBrut(x: SessionJournal, t: Tables): string[] {
  const st = deLaSession(t.sessions, x.session_id);
  if (st.length !== 1) return [];
  const brut = (st[0] as Json).raw_stream;
  const attendu = `${String(Buffer.byteLength(x.stdout, 'utf8'))} octets, sha256 ${x.stdout_sha256.slice(0, 12)}`;
  if (typeof brut !== 'string') return [`${cle(x)} : raw_stream ${rendu(typeof brut)} au lieu du stdout de la session (${attendu})`];
  if (brut === x.stdout && sha(brut) === x.stdout_sha256) return [];
  return [`${cle(x)} : raw_stream (${String(Buffer.byteLength(brut, 'utf8'))} octets, sha256 ${sha(brut).slice(0, 12)}) n'est pas le stdout complet de la session (${attendu})`];
}

/** IV (A1) : la session E3 a bien recu le plan volumineux et rendu plus de 3 Mio. */
function preconditionsVolumineuses(x: SessionJournal): string[] {
  const p: string[] = [];
  const tailles = new Map(resultatsDe(x.plan_effectif).map((r) => [r.tool_use_id, r.octets]));
  for (const [id, n] of Object.entries(VOLUMINEUX_A1)) {
    const vu = [...tailles.entries()].find(([k]) => k.startsWith(`${id}_`))?.[1];
    if (vu !== n) p.push(`PRECONDITION ${cle(x)} : resultat ${id} de ${rendu(vu)} octets dans le plan effectif, attendu ${String(n)} (plan volumineux non applique)`);
  }
  const octets = Buffer.byteLength(x.stdout, 'utf8');
  if (x.format !== 'stream-json') return p;
  if (octets < STDOUT_VOLUMINEUX_MIN_OCTETS) p.push(`PRECONDITION ${cle(x)} : stdout de ${String(octets)} octets, attendu au moins ${String(STDOUT_VOLUMINEUX_MIN_OCTETS)}`);
  const plusLongue = x.stdout.split('\n').reduce((m, l) => Math.max(m, Buffer.byteLength(l, 'utf8')), 0);
  if (plusLongue <= MAX_ARG_STRLEN) p.push(`PRECONDITION ${cle(x)} : aucune ligne du flux de plus de ${String(MAX_ARG_STRLEN)} octets (la plus longue : ${String(plusLongue)})`);
  return p;
}

/** SC-011 : les `tools` du premier evenement system/init du flux stream-json, ou null. */
function outilsDeLInitDuFlux(stdout: string): string[] | null {
  for (const l of stdout.split('\n')) {
    if (l.trim() === '') continue;
    try {
      const o = JSON.parse(l) as Json;
      if (o.type === 'system' && o.subtype === 'init') return Array.isArray(o.tools) ? (o.tools as unknown[]).map(String) : null;
    } catch {
      /* ligne non JSON : ignoree */
    }
  }
  return null;
}

function sessionsDe(s: Scenario, run: string): SessionJournal[] {
  return s.sessions.filter((x) => x.run === run);
}

/** Lignes du grand livre dont la session n'est pas une session lancee dans cette base. */
function lignesOrphelines(s: Scenario, run: string, t: Tables): string[] {
  const ids = new Set(sessionsDe(s, run).map((x) => x.session_id));
  const d: string[] = [];
  for (const [nom, l] of [[T_LEDGER, t.ledger], [T_OUTILS, t.outils], [T_COUTS, t.couts], [T_GENRES, t.genres], [T_CIBLES, t.cibles]] as const) {
    const etrangeres = (l ?? []).filter((r) => !ids.has(String(r.session_id)));
    if (etrangeres.length > 0) d.push(`${run} : ${String(etrangeres.length)} ligne(s) de ${nom} sans session lancee ${rendu([...new Set(etrangeres.map((r) => r.session_id))].slice(0, 3))}`);
  }
  return d;
}

/* ─────────────────────────────── II.9 : genres de Bash:autre et cibles */

const comptesDeLigne = (r: Json): Comptes => ({
  entree: nombre(r.input_tokens),
  sortie: nombre(r.direct_output_tokens),
  cache_ecrit: nombre(r.direct_cache_creation_tokens),
  cache_lu: nombre(r.persistence_cache_read_tokens),
});
const plusComptes = (a: Comptes, b: Comptes): Comptes => ({ entree: a.entree + b.entree, sortie: a.sortie + b.sortie, cache_ecrit: a.cache_ecrit + b.cache_ecrit, cache_lu: a.cache_lu + b.cache_lu });
const quatre = (c: Comptes): string => rendu([c.entree, c.sortie, c.cache_ecrit, c.cache_lu]);

/** II.9 : Bash:autre par genre ; somme des genres = la ligne Bash:autre des couts ; valeurs attendues si donnees. */
function defautsDeGenres(x: SessionJournal, t: Tables, bashAutre: Comptes, attendu: Record<Genre, Comptes> | null): { defauts: string[]; parGenre: Map<string, Comptes> } {
  const et = cle(x);
  const parGenre = new Map<string, Comptes>();
  if (t.genres === null) return { defauts: [`${et} : table ${T_GENRES} absente (repartition de Bash:autre par genre, II.9)`], parGenre };
  const d: string[] = [];
  for (const r of deLaSession(t.genres, x.session_id)) {
    const g = String(r.genre);
    if (!(GENRES as readonly string[]).includes(g)) d.push(`${et} : genre inconnu ${rendu(g)} dans ${T_GENRES}`);
    if (parGenre.has(g)) d.push(`${et} : genre ${g} present plusieurs fois dans ${T_GENRES}`);
    parGenre.set(g, comptesDeLigne(r));
  }
  const somme = [...parGenre.values()].reduce(plusComptes, { ...ZERO });
  if (canonique(somme) !== canonique(bashAutre)) d.push(`${et} : somme des genres ${quatre(somme)} != cout Bash:autre ${quatre(bashAutre)} (entree/sortie/cache ecrit/cache lu)`);
  if (attendu !== null) {
    for (const g of GENRES) {
      const vu = parGenre.get(g) ?? ZERO;
      if (canonique(vu) !== canonique(attendu[g])) d.push(`${et} genre ${g} de Bash:autre : ${quatre(vu)} au lieu de ${quatre(attendu[g])}`);
    }
  }
  return { defauts: d, parGenre };
}

/** II.9 : repartition par cible ; par portee, somme = categorie ou genre ; valeurs attendues si donnees. */
function defautsDeCibles(
  x: SessionJournal,
  t: Tables,
  parCategorie: Map<string, Comptes>,
  parGenre: Map<string, Comptes>,
  attendu: Partial<Record<Portee, Partial<Record<Cible, Comptes>>>> | null,
): string[] {
  const et = cle(x);
  if (t.cibles === null) return [`${et} : table ${T_CIBLES} absente (repartition par cible, II.9)`];
  const d: string[] = [];
  const vus = new Map<string, Comptes>();
  for (const r of deLaSession(t.cibles, x.session_id)) {
    const k = `${String(r.scope)}|${String(r.target)}`;
    if (!(PORTEES as readonly string[]).includes(String(r.scope)) || !(CIBLES as readonly string[]).includes(String(r.target))) d.push(`${et} : portee/cible inconnue ${rendu(k)} dans ${T_CIBLES}`);
    if (vus.has(k)) d.push(`${et} : ${k} present plusieurs fois dans ${T_CIBLES}`);
    vus.set(k, comptesDeLigne(r));
  }
  for (const p of PORTEES) {
    const somme = CIBLES.reduce((acc, c) => plusComptes(acc, vus.get(`${p}|${c}`) ?? ZERO), { ...ZERO });
    const genre = p === 'lecture' || p === 'ecriture';
    const ref = (genre ? parGenre.get(p) : parCategorie.get(p)) ?? ZERO;
    if (canonique(somme) !== canonique(ref)) d.push(`${et} portee ${p} : somme des cibles ${quatre(somme)} != cout ${genre ? 'du genre' : 'de la categorie'} ${quatre(ref)}`);
    if (attendu === null) continue;
    for (const c of CIBLES) {
      const vu = vus.get(`${p}|${c}`) ?? ZERO;
      const a = attendu[p]?.[c] ?? ZERO;
      if (canonique(vu) !== canonique(a)) d.push(`${et} portee ${p} cible ${c} : ${quatre(vu)} au lieu de ${quatre(a)}`);
    }
  }
  return d;
}

/* ─────────────────────────────── II.10 : reconstruction */

function lancerBench(etiquette: string, sousCommande: string, drapeaux: string[], env: NodeJS.ProcessEnv): Promise<Execution> {
  const entree = entreeCliJs();
  if (entree === null) return Promise.resolve({ etiquette, exit: null, signal: null, stdout: '', stderr: 'aucune entree JavaScript de apps/cli' });
  return new Promise((resolve) => {
    let stdout = '';
    let stderr = '';
    const enfant = spawn('node', [entree, sousCommande, ...drapeaux], { cwd: REPO, env, stdio: ['ignore', 'pipe', 'pipe'] });
    enfant.stdout?.on('data', (d: Buffer) => {
      stdout += d.toString('utf8');
    });
    enfant.stderr?.on('data', (d: Buffer) => {
      stderr += d.toString('utf8');
    });
    const minuterie = setTimeout(() => enfant.kill('SIGKILL'), PROC_TIMEOUT_MS);
    enfant.on('error', (e) => {
      clearTimeout(minuterie);
      resolve({ etiquette, exit: null, signal: null, stdout, stderr: `${stderr}${String(e)}` });
    });
    enfant.on('exit', (code, signal) => {
      clearTimeout(minuterie);
      resolve({ etiquette, exit: code, signal, stdout, stderr });
    });
  });
}

/** Les six tables du grand livre, lignes triees en JSON canonique (`created_at` des sessions mis a part). */
function releve(db: string): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const nom of [T_SESSIONS, T_LEDGER, T_OUTILS, T_COUTS, T_GENRES, T_CIBLES]) {
    const l = lignesDe(db, nom);
    out[nom] =
      l === null
        ? ['<table absente>']
        : l
            .map((r) => {
              const { created_at: _c, ...reste } = r;
              return canonique(reste);
            })
            .sort();
  }
  return out;
}
function ecartsDeReleve(et: string, avant: Record<string, string[]>, apres: Record<string, string[]>): string[] {
  const d: string[] = [];
  for (const [nom, a] of Object.entries(avant)) {
    const b = apres[nom] ?? [];
    const manquantes = a.filter((l) => !b.includes(l));
    const enPlus = b.filter((l) => !a.includes(l));
    if (manquantes.length > 0 || enPlus.length > 0 || a.length !== b.length) {
      d.push(`${et} : ${nom} differe de la persistance directe (${String(a.length)} ligne(s) avant, ${String(b.length)} apres ; absente(s) ${court(manquantes.slice(0, 2).join(' ; '), 400)} ; en plus ${court(enPlus.slice(0, 2).join(' ; '), 400)})`);
    }
  }
  return d;
}
function jsonDe(s: string): Json | null {
  const t = s.trim();
  for (const cand of [t, t.slice(Math.max(0, t.indexOf('{')))]) {
    try {
      const v = JSON.parse(cand) as unknown;
      if (estObjet(v)) return v;
    } catch {
      /* pas du JSON */
    }
  }
  return null;
}

/** II.10 : abime la base (banc anterieur), reconstruit deux fois, compare au releve de la persistance directe. */
async function defautsDeReconstruction(s: Scenario, run: string, statut: string): Promise<string[]> {
  const d: string[] = [];
  const db = s.bases[run] as string;
  const campagne = s.campagnes[run] as string;
  const env = s.envs[run] as NodeJS.ProcessEnv;
  const ses = sessionsDe(s, run);
  const avant = releve(db);
  const cible = ses[0];
  if (cible === undefined) return [`${run} : aucune session a reconstruire`];
  if (statut === STATUT_REUSSI) {
    const sid = sqlLit(cible.session_id);
    const abimer = [
      `DELETE FROM ${T_COUTS} WHERE session_id = ${sid}`,
      `UPDATE ${T_OUTILS} SET category = 'texte', result_size_bytes = NULL WHERE session_id = ${sid}`,
      `UPDATE ${T_SESSIONS} SET status = 'outil_inconnu' WHERE session_id = ${sid}`,
    ];
    if (tableExiste(db, T_GENRES)) abimer.push(`DELETE FROM ${T_GENRES} WHERE session_id = ${sid}`);
    for (const sql of abimer) {
      const r = psql(db, sql);
      if (!r.ok) d.push(`${run} : base non abimee (${sql}) : ${court(r.out, 200)}`);
    }
    for (const col of ['bash_genre', 'targets']) psql(db, `UPDATE ${T_OUTILS} SET ${col} = NULL WHERE session_id = ${sid}`);
  }
  const sorties: (Json | null)[] = [];
  for (const passe of [1, 2]) {
    const ex = await lancerBench(`${run}-rebuild-${String(passe)}`, 'token-ledger-rebuild', ['--campaign-id', campagne, '--postgres-database', db], env);
    const j = jsonDe(ex.stdout);
    sorties.push(j);
    if (ex.exit !== 0) d.push(`${run} token-ledger-rebuild (passe ${String(passe)}) : ${resume(ex)}`);
    if (j === null) {
      d.push(`${run} token-ledger-rebuild (passe ${String(passe)}) : aucun objet JSON sur stdout (${court(ex.stdout, 200)})`);
      continue;
    }
    if (nombre(j.sessions_rebuilt) !== ses.length) d.push(`${run} token-ledger-rebuild : sessions_rebuilt ${rendu(j.sessions_rebuilt)}, attendu ${String(ses.length)}`);
    const st = Array.isArray(j.sessions) ? (j.sessions as unknown[]).filter(estObjet) : [];
    for (const x of ses) {
      const e = st.filter((v) => v.session_id === x.session_id);
      if (e.length !== 1 || e[0]?.status !== statut) d.push(`${cle(x)} : token-ledger-rebuild rend ${rendu(e.map((v) => v.status))}, attendu [${rendu(statut)}]`);
    }
    d.push(...ecartsDeReleve(`${run} apres reconstruction (passe ${String(passe)})`, avant, releve(db)));
  }
  if (sorties[0] !== null && sorties[1] !== null && canonique(sorties[0]) !== canonique(sorties[1])) d.push(`${run} token-ledger-rebuild non idempotente : ${court(rendu(sorties[0]), 300)} puis ${court(rendu(sorties[1]), 300)}`);
  return d;
}

/* ═══════════════════════════════════════════════════════════════════ cas */

describe('T90 — le grand livre des jetons de chaque session du candidat', () => {
  test(
    'T90.A1 — de bout en bout, une ligne par appel au modele avec la sortie de api_request, chaque outil rattache par request_id, sommes egales a modelUsage',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      const E1 = s.executions.E1 as Execution;
      if (E1.exit !== 0) defauts.push(`E1 : ${resume(E1)}`);
      const t = tables(s.bases.E1 as string);
      if (t.sessions === null) defauts.push(`table ${T_SESSIONS} absente`);
      for (const x of sessionsDe(s, 'E1')) {
        defauts.push(...defautsDeLancement(x));
        const st = deLaSession(t.sessions, x.session_id);
        if (st.length !== 1 || st[0]?.status !== STATUT_REUSSI) defauts.push(`${cle(x)} : statut ${rendu(st.map((r) => r.status))} dans ${T_SESSIONS}, attendu [${rendu(STATUT_REUSSI)}]`);
        defauts.push(...defautsDuGrandLivre(x, t));
        defauts.push(...couts(x, t).defauts);
      }
      defauts.push(...lignesOrphelines(s, 'E1', t));
      for (const x of sessionsDe(s, 'E1')) defauts.push(...defautsDeFluxBrut(x, t));

      // III.E3 : la meme session, au stdout stream-json de plus de 3 Mio (session reelle).
      const E3 = s.executions.E3 as Execution;
      if (E3.exit !== 0) {
        const e2big = `${E3.stdout}\n${E3.stderr}`.includes('E2BIG');
        defauts.push(`E3 (stdout > 3 Mio) : ${resume(E3)}${e2big ? ` — E2BIG : une requete SQL de plus de ${String(MAX_ARG_STRLEN)} octets passee en argument (psql -c) ; la sortie d'une session reelle ne tient pas dans argv` : ''}`);
      }
      const t3 = tables(s.bases.E3 as string);
      if (t3.sessions === null) defauts.push(`E3 : table ${T_SESSIONS} absente`);
      for (const x of sessionsDe(s, 'E3')) {
        defauts.push(...preconditionsVolumineuses(x));
        defauts.push(...defautsDeLancement(x));
        const st = deLaSession(t3.sessions, x.session_id);
        if (st.length !== 1 || st[0]?.status !== STATUT_REUSSI) defauts.push(`${cle(x)} : statut ${rendu(st.map((r) => r.status))} dans ${T_SESSIONS}, attendu [${rendu(STATUT_REUSSI)}]`);
        defauts.push(...defautsDuGrandLivre(x, t3));
        defauts.push(...couts(x, t3).defauts);
        defauts.push(...defautsDeFluxBrut(x, t3));
      }
      defauts.push(...lignesOrphelines(s, 'E3', t3));

      // II.10 : reconstruction depuis raw_stream et raw_otel = persistance directe, idempotente.
      for (const run of ['E1', 'E3']) defauts.push(...(await defautsDeReconstruction(s, run, STATUT_REUSSI)));
      aucunDefaut(defauts, 'une-ligne-par-appel-sortie-de-api-request-outils-par-request-id-sommes-egales-a-modelusage');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T90.A2 — sur une session fabriquee, categories, cout direct et cout de persistance calcules a la main, somme egale a modelUsage',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      const E2 = s.executions.E2 as Execution;
      if (E2.exit !== 0) defauts.push(`E2 : ${resume(E2)}`);
      const t = tables(s.bases.E2 as string);
      const ses = sessionsDe(s, 'E2');
      for (const x of ses) {
        defauts.push(...defautsDeLancement(x));
        const st = deLaSession(t.sessions, x.session_id);
        if (st.length !== 1 || st[0]?.status !== STATUT_REUSSI) defauts.push(`${cle(x)} : statut ${rendu(st.map((r) => r.status))} dans ${T_SESSIONS}, attendu [${rendu(STATUT_REUSSI)}]`);
        defauts.push(...defautsDuGrandLivre(x, t));
        const c = couts(x, t);
        defauts.push(...c.defauts);
        if (t.couts !== null) {
          for (const cat of CATEGORIES) {
            const vu = c.parCategorie.get(cat) ?? { entree: 0, sortie: 0, cache_ecrit: 0, cache_lu: 0 };
            const attendu = VENTILATION_A2[cat];
            if (canonique(vu) !== canonique(attendu)) {
              defauts.push(`${cle(x)} categorie ${cat} : entree/sortie/cache ecrit (direct)/cache lu (persistance) ${rendu([vu.entree, vu.sortie, vu.cache_ecrit, vu.cache_lu])} au lieu de ${rendu([attendu.entree, attendu.sortie, attendu.cache_ecrit, attendu.cache_lu])}`);
            }
          }
        }
        const mu = Object.values(x.model_usage).reduce(
          (a, u) => ({ entree: a.entree + u.inputTokens, sortie: a.sortie + u.outputTokens, cache_ecrit: a.cache_ecrit + u.cacheCreationInputTokens, cache_lu: a.cache_lu + u.cacheReadInputTokens }),
          { entree: 0, sortie: 0, cache_ecrit: 0, cache_lu: 0 },
        );
        exige(canonique(mu) === canonique(MODEL_USAGE_A2), 'model-usage-de-la-session-a2-conforme-au-calcul-a-la-main', `PRECONDITION modelUsage de la session A2 ${rendu(mu)} != ${rendu(MODEL_USAGE_A2)}`);
        // II.9 : le seul Bash:autre de A2 (b3 `git status --short`) est une lecture ; cibles sommant aux categories.
        const g = defautsDeGenres(x, t, VENTILATION_A2['Bash:autre'], { lecture: VENTILATION_A2['Bash:autre'], ecriture: ZERO, git: ZERO, autre: ZERO });
        defauts.push(...g.defauts);
        defauts.push(...defautsDeCibles(x, t, c.parCategorie, g.parGenre, null));
      }
      defauts.push(...lignesOrphelines(s, 'E2', t));

      // II.6 : E4, appels rejetes par la CLI comme outil inexistant — pas un echec.
      const E4 = s.executions.E4 as Execution;
      const cause = (x: Execution): string => (`${x.stdout}\n${x.stderr}`.includes('outil_inconnu') ? " — outil_inconnu sur un appel REJETE par la CLI (No such tool available), qui n'est pas un echec (II.6)" : '');
      if (E4.exit !== 0) defauts.push(`E4 (appels rejetes) : ${resume(E4)}${cause(E4)}`);
      const t4 = tables(s.bases.E4 as string);
      if (t4.sessions === null) defauts.push(`E4 : table ${T_SESSIONS} absente`);
      if (sessionsDe(s, 'E4').length === 0) defauts.push('E4 : aucune session');
      for (const x of sessionsDe(s, 'E4')) {
        defauts.push(...defautsDeLancement(x));
        const st = deLaSession(t4.sessions, x.session_id);
        if (st.length !== 1 || st[0]?.status !== STATUT_REUSSI) {
          const inconnu = st.some((r) => r.status === 'outil_inconnu') ? ` — appels REJETES par la CLI ${rendu(Object.values(REJETS_ATTENDUS).map((r) => r.nom))} (tool_result is_error, "No such tool available") classes outil_inconnu au lieu de II.6` : '';
          defauts.push(`${cle(x)} : statut ${rendu(st.map((r) => r.status))} dans ${T_SESSIONS}, attendu [${rendu(STATUT_REUSSI)}]${inconnu}`);
        }
        defauts.push(...defautsDuGrandLivre(x, t4, { rejets: true }));
        const c = couts(x, t4);
        defauts.push(...c.defauts);
        if (t4.couts !== null) {
          for (const cat of CATEGORIES) {
            const vu = c.parCategorie.get(cat) ?? ZERO;
            const attendu = VENTILATION_REJETS[cat];
            if (canonique(vu) !== canonique(attendu)) {
              defauts.push(`${cle(x)} categorie ${cat} : entree/sortie/cache ecrit (direct)/cache lu (persistance) ${rendu([vu.entree, vu.sortie, vu.cache_ecrit, vu.cache_lu])} au lieu de ${rendu([attendu.entree, attendu.sortie, attendu.cache_ecrit, attendu.cache_lu])}`);
            }
          }
        }
        defauts.push(...defautsDeFluxBrut(x, t4));
        const mu = Object.values(x.model_usage).reduce(
          (a, u) => ({ entree: a.entree + u.inputTokens, sortie: a.sortie + u.outputTokens, cache_ecrit: a.cache_ecrit + u.cacheCreationInputTokens, cache_lu: a.cache_lu + u.cacheReadInputTokens }),
          { ...ZERO },
        );
        exige(canonique(mu) === canonique(MODEL_USAGE_REJETS), 'model-usage-de-la-session-rejets-conforme-au-calcul-a-la-main', `PRECONDITION modelUsage de la session REJETS ${rendu(mu)} != ${rendu(MODEL_USAGE_REJETS)}`);
        // II.9 : le seul Bash:autre de REJETS (b0 `bash` `ls -la src`, rejete) est une lecture.
        const g = defautsDeGenres(x, t4, VENTILATION_REJETS['Bash:autre'], { lecture: VENTILATION_REJETS['Bash:autre'], ecriture: ZERO, git: ZERO, autre: ZERO });
        defauts.push(...g.defauts);
        defauts.push(...defautsDeCibles(x, t4, c.parCategorie, g.parGenre, null));
      }
      defauts.push(...lignesOrphelines(s, 'E4', t4));

      // II.2 et II.9 : E5, entiers des tool_result en stringValue, genres de Bash:autre et cibles.
      const E5 = s.executions.E5 as Execution;
      if (E5 === undefined || E5.exit !== 0) defauts.push(`E5 (plan CIBLES) : ${E5 === undefined ? 'execution absente' : resume(E5)}`);
      const t5 = tables(s.bases.E5 as string);
      if (t5.sessions === null) defauts.push(`E5 : table ${T_SESSIONS} absente`);
      if (sessionsDe(s, 'E5').length === 0) defauts.push('E5 : aucune session');
      for (const x of sessionsDe(s, 'E5')) {
        defauts.push(...defautsDeLancement(x));
        const st = deLaSession(t5.sessions, x.session_id);
        if (st.length !== 1 || st[0]?.status !== STATUT_REUSSI) defauts.push(`${cle(x)} : statut ${rendu(st.map((r) => r.status))} dans ${T_SESSIONS}, attendu [${rendu(STATUT_REUSSI)}]`);
        defauts.push(...defautsDuGrandLivre(x, t5, { genres: true }));
        const c = couts(x, t5);
        defauts.push(...c.defauts);
        if (t5.couts !== null) {
          for (const cat of CATEGORIES) {
            const vu = c.parCategorie.get(cat) ?? ZERO;
            const attendu = VENTILATION_CIBLES[cat];
            if (canonique(vu) !== canonique(attendu)) {
              const texte = cat === 'texte' && vu.cache_ecrit > attendu.cache_ecrit ? ' — cache ecrit des resultats renvoye a texte : tool_result_size_bytes en stringValue non lu comme un entier' : '';
              defauts.push(`${cle(x)} categorie ${cat} : entree/sortie/cache ecrit (direct)/cache lu (persistance) ${quatre(vu)} au lieu de ${quatre(attendu)}${texte}`);
            }
          }
        }
        const g = defautsDeGenres(x, t5, c.parCategorie.get('Bash:autre') ?? ZERO, GENRES_CIBLES);
        defauts.push(...g.defauts);
        defauts.push(...defautsDeCibles(x, t5, c.parCategorie, g.parGenre, CIBLES_CIBLES));
        defauts.push(...defautsDeFluxBrut(x, t5));
        const mu = Object.values(x.model_usage).reduce(
          (a, u) => ({ entree: a.entree + u.inputTokens, sortie: a.sortie + u.outputTokens, cache_ecrit: a.cache_ecrit + u.cacheCreationInputTokens, cache_lu: a.cache_lu + u.cacheReadInputTokens }),
          { ...ZERO },
        );
        exige(canonique(mu) === canonique(MODEL_USAGE_CIBLES), 'model-usage-de-la-session-cibles-conforme-au-calcul-a-la-main', `PRECONDITION modelUsage de la session CIBLES ${rendu(mu)} != ${rendu(MODEL_USAGE_CIBLES)}`);
      }
      defauts.push(...lignesOrphelines(s, 'E5', t5));
      aucunDefaut(defauts, 'ventilation-a2-egale-au-calcul-a-la-main-et-a-modelusage');
    },
    CASE_TIMEOUT_MS,
  );

  test(
    'T90.A3 — api_request manquant, somme differente de modelUsage et outil inconnu : trois echecs nommes distincts, donnees brutes conservees, aucune ligne silencieuse ; argv inchange hors stream-json et --verbose, environnement inchange, telemetrie par le settings.json de CLAUDE_CONFIG_DIR',
    async () => {
      const s = await scenario();
      exigePreconditions(s);
      const defauts: string[] = [];
      // ── 1. Les trois pannes ──
      const vusCodes: string[] = [];
      for (const [run, code] of [['P1', 'api_request_manquant'], ['P2', 'somme_differente_de_model_usage'], ['P3', 'outil_inconnu']] as const) {
        const ex = s.executions[run] as Execution;
        if (ex.exit === 0) defauts.push(`${run} (${code}) : pilot-conduct sort 0 malgre la panne (${resume(ex)})`);
        if (!`${ex.stdout}\n${ex.stderr}`.includes(code)) defauts.push(`${run} : l'echec n'est pas nomme ${code} sur la sortie de pilot-conduct (${resume(ex)})`);
        const t = tables(s.bases[run] as string);
        if (t.sessions === null) {
          defauts.push(`${run} : table ${T_SESSIONS} absente (donnees brutes non conservees)`);
          continue;
        }
        for (const x of sessionsDe(s, run)) {
          const st = deLaSession(t.sessions, x.session_id);
          if (st.length !== 1) {
            defauts.push(`${cle(x)} : ${String(st.length)} ligne(s) dans ${T_SESSIONS}, attendu 1`);
            continue;
          }
          const r = st[0] as Json;
          vusCodes.push(String(r.status));
          if (r.status !== code) defauts.push(`${cle(x)} : statut ${rendu(r.status)}, attendu ${rendu(code)}`);
          if (r.raw_stream !== x.stdout) defauts.push(`${cle(x)} : raw_stream (${String(typeof r.raw_stream === 'string' ? r.raw_stream.length : r.raw_stream)} caracteres) n'est pas le stdout de la session (${String(x.stdout.length)} caracteres, sha256 ${x.stdout_sha256.slice(0, 12)})`);
          const bruts = Array.isArray(r.raw_otel) ? (r.raw_otel as unknown[]).map(canonique) : typeof r.raw_otel === 'string' ? ((): string[] => { try { const v = JSON.parse(r.raw_otel) as unknown; return Array.isArray(v) ? v.map(canonique) : []; } catch { return []; } })() : [];
          const postes = x.otel.envois.filter((e) => e.chemin === '/v1/logs');
          if (postes.length === 0) defauts.push(`${cle(x)} : aucun corps /v1/logs POSTe par la session (telemetrie absente)`);
          const perdus = postes.filter((e) => !bruts.includes(canonique(e.corps)));
          if (perdus.length > 0) defauts.push(`${cle(x)} : ${String(perdus.length)}/${String(postes.length)} corps OTLP /v1/logs POSTe(s) absent(s) de raw_otel`);
          for (const [nom, l] of [[T_LEDGER, t.ledger], [T_OUTILS, t.outils], [T_COUTS, t.couts], [T_GENRES, t.genres], [T_CIBLES, t.cibles]] as const) {
            const n = deLaSession(l, x.session_id).length;
            if (n > 0) defauts.push(`${cle(x)} (${code}) : ${String(n)} ligne(s) silencieuse(s) dans ${nom}`);
          }
        }
      }
      if (new Set(vusCodes).size !== 3 || !CODES.every((c) => vusCodes.includes(c))) defauts.push(`statuts des trois pannes ${rendu(vusCodes)}, attendu trois codes distincts ${rendu(CODES)}`);
      // II.10 : la reconstruction d'une session en echec garde son code et ne cree aucune ligne.
      defauts.push(...(await defautsDeReconstruction(s, 'P1', 'api_request_manquant')));

      // ── 1 bis. P4 : un outil hors liste EXECUTE reste outil_inconnu, a cote d'appels rejetes (II.6) ──
      {
        const ex = s.executions.P4 as Execution;
        if (ex.exit === 0) defauts.push(`P4 (outil_inconnu execute parmi des appels rejetes) : pilot-conduct sort 0 malgre l'outil WebFetch execute (${resume(ex)})`);
        if (!`${ex.stdout}\n${ex.stderr}`.includes('outil_inconnu')) defauts.push(`P4 : l'echec n'est pas nomme outil_inconnu sur la sortie de pilot-conduct (${resume(ex)})`);
        const t = tables(s.bases.P4 as string);
        if (t.sessions === null) defauts.push(`P4 : table ${T_SESSIONS} absente (donnees brutes non conservees)`);
        if (sessionsDe(s, 'P4').length === 0) defauts.push('P4 : aucune session');
        for (const x of sessionsDe(s, 'P4')) {
          const st = deLaSession(t.sessions, x.session_id);
          if (st.length !== 1) {
            defauts.push(`${cle(x)} : ${String(st.length)} ligne(s) dans ${T_SESSIONS}, attendu 1`);
            continue;
          }
          const r = st[0] as Json;
          if (r.status !== 'outil_inconnu') defauts.push(`${cle(x)} : statut ${rendu(r.status)}, attendu "outil_inconnu" (WebFetch EXECUTE, tool_result ordinaire en erreur : pas un appel rejete de II.6)`);
          if (r.raw_stream !== x.stdout) defauts.push(`${cle(x)} : raw_stream n'est pas le stdout de la session (sha256 ${x.stdout_sha256.slice(0, 12)})`);
          const bruts = Array.isArray(r.raw_otel) ? (r.raw_otel as unknown[]).map(canonique) : typeof r.raw_otel === 'string' ? ((): string[] => { try { const v = JSON.parse(r.raw_otel) as unknown; return Array.isArray(v) ? v.map(canonique) : []; } catch { return []; } })() : [];
          const postes = x.otel.envois.filter((e) => e.chemin === '/v1/logs');
          if (postes.length === 0) defauts.push(`${cle(x)} : aucun corps /v1/logs POSTe par la session (telemetrie absente)`);
          const perdus = postes.filter((e) => !bruts.includes(canonique(e.corps)));
          if (perdus.length > 0) defauts.push(`${cle(x)} : ${String(perdus.length)}/${String(postes.length)} corps OTLP /v1/logs POSTe(s) absent(s) de raw_otel`);
          for (const [nom, l] of [[T_LEDGER, t.ledger], [T_OUTILS, t.outils], [T_COUTS, t.couts], [T_GENRES, t.genres], [T_CIBLES, t.cibles]] as const) {
            const n = deLaSession(l, x.session_id).length;
            if (n > 0) defauts.push(`${cle(x)} (outil_inconnu) : ${String(n)} ligne(s) silencieuse(s) dans ${nom}`);
          }
        }
      }

      // ── 1 ter. P5 (SC-011) : un outil hors liste EXPOSE par l'init, jamais appele ──
      {
        const ex = s.executions.P5 as Execution;
        if (ex === undefined) defauts.push('P5 : execution absente');
        else {
          if (ex.exit === 0) defauts.push(`P5 (${CODE_OUTILS_EXPOSES}) : pilot-conduct sort 0 malgre Monitor annonce par l'init (${resume(ex)})`);
          if (!`${ex.stdout}\n${ex.stderr}`.includes(CODE_OUTILS_EXPOSES)) defauts.push(`P5 : l'echec n'est pas nomme ${CODE_OUTILS_EXPOSES} sur la sortie de pilot-conduct (${resume(ex)})`);
        }
        const t = tables(s.bases.P5 as string);
        if (t.sessions === null) defauts.push(`P5 : table ${T_SESSIONS} absente (donnees brutes non conservees)`);
        if (sessionsDe(s, 'P5').length === 0) defauts.push('P5 : aucune session');
        for (const x of sessionsDe(s, 'P5')) {
          const init = outilsDeLInitDuFlux(x.stdout);
          if (init === null || !init.includes('Monitor')) defauts.push(`${cle(x)} : PRECONDITION l'init du flux n'annonce pas Monitor (${rendu(init)})`);
          const st = deLaSession(t.sessions, x.session_id);
          if (st.length !== 1) {
            defauts.push(`${cle(x)} : ${String(st.length)} ligne(s) dans ${T_SESSIONS}, attendu 1`);
            continue;
          }
          const r = st[0] as Json;
          if (r.status !== CODE_OUTILS_EXPOSES) defauts.push(`${cle(x)} : statut ${rendu(r.status)}, attendu ${rendu(CODE_OUTILS_EXPOSES)} (Monitor annonce par system/init, SC-011)`);
          if (CODES.includes(r.status as (typeof CODES)[number])) defauts.push(`${cle(x)} : le code ${rendu(r.status)} n'est pas distinct des trois autres`);
          if (r.raw_stream !== x.stdout) defauts.push(`${cle(x)} : raw_stream n'est pas le stdout de la session (sha256 ${x.stdout_sha256.slice(0, 12)})`);
          const bruts = Array.isArray(r.raw_otel) ? (r.raw_otel as unknown[]).map(canonique) : typeof r.raw_otel === 'string' ? ((): string[] => { try { const v = JSON.parse(r.raw_otel) as unknown; return Array.isArray(v) ? v.map(canonique) : []; } catch { return []; } })() : [];
          const postes = x.otel.envois.filter((e) => e.chemin === '/v1/logs');
          if (postes.length === 0) defauts.push(`${cle(x)} : aucun corps /v1/logs POSTe par la session (telemetrie absente)`);
          const perdus = postes.filter((e) => !bruts.includes(canonique(e.corps)));
          if (perdus.length > 0) defauts.push(`${cle(x)} : ${String(perdus.length)}/${String(postes.length)} corps OTLP /v1/logs POSTe(s) absent(s) de raw_otel`);
          for (const [nom, l] of [[T_LEDGER, t.ledger], [T_OUTILS, t.outils], [T_COUTS, t.couts], [T_GENRES, t.genres], [T_CIBLES, t.cibles]] as const) {
            const n = deLaSession(l, x.session_id).length;
            if (n > 0) defauts.push(`${cle(x)} (${CODE_OUTILS_EXPOSES}) : ${String(n)} ligne(s) silencieuse(s) dans ${nom}`);
          }
        }
      }

      // ── 1 quater. SC-011 : hors P5, l'init de toute session n'expose que les sept outils ──
      for (const x of s.sessions) {
        if (x.run === 'P5') continue;
        const init = outilsDeLInitDuFlux(x.stdout);
        if (init === null) defauts.push(`${cle(x)} : aucun evenement system/init dans le flux`);
        else {
          const hors = init.filter((o) => !OUTILS_AUTORISES.includes(o));
          if (hors.length > 0) defauts.push(`${cle(x)} : l'init expose ${String(hors.length)} outil(s) hors liste (${court(rendu(hors), 200)}) : --tools absent ou different (SC-011)`);
        }
      }

      // ── 1 quinquies. II.8 : connexion keep-alive inactive 6 s, toujours ouverte, envoi recu ──
      {
        const planA2 = JSON.parse(fs.readFileSync(PLAN_A2, 'utf8')) as Plan;
        const pause = planA2.pause_keepalive_ms;
        if (typeof pause !== 'number' || pause <= 5_000) defauts.push(`PRECONDITION II.8 : le plan A2 doit porter pause_keepalive_ms > 5000 (lu ${rendu(pause)})`);
        const t = tables(s.bases.E2 as string);
        const e2 = s.sessions.filter((x) => x.run === 'E2');
        if (e2.length !== 1) defauts.push(`II.8 : ${String(e2.length)} session(s) E2, attendu 1`);
        for (const x of e2) {
          const postes = x.otel.envois.filter((e) => e.chemin === '/v1/logs');
          if (postes.length !== 2) {
            defauts.push(`${cle(x)} : ${String(postes.length)} lot(s) /v1/logs, attendu 2 (II.8)`);
            continue;
          }
          const [a, b] = postes as [Envoi, Envoi];
          if (typeof pause === 'number' && (b.attente_ms ?? 0) < pause) defauts.push(`${cle(x)} : pause observee ${rendu(b.attente_ms)} ms avant le second lot, attendu >= ${String(pause)} (faux perime ?)`);
          for (const [k, e] of [['premier', a], ['second', b]] as const) {
            if (e.statut === null || e.statut < 200 || e.statut >= 300) defauts.push(`${cle(x)} : ${k} lot /v1/logs refuse apres inactivite (statut ${String(e.statut)}, ${String(e.erreur)}) (II.8)`);
          }
          if (b.socket_reutilisee !== true || a.port_local === null || a.port_local === undefined || b.port_local !== a.port_local) {
            defauts.push(`${cle(x)} : apres ${rendu(b.attente_ms)} ms d'inactivite, le second lot n'est pas parti sur la socket du premier (ports ${rendu(a.port_local)} puis ${rendu(b.port_local)}, reutilisee ${rendu(b.socket_reutilisee)}) : le collecteur ferme une connexion keep-alive avant l'intervalle d'export de la CLI (II.8)`);
          }
          const st = deLaSession(t.sessions, x.session_id)[0] as Json | undefined;
          const bruts = st === undefined ? [] : Array.isArray(st.raw_otel) ? (st.raw_otel as unknown[]).map(canonique) : [];
          const perdus = postes.filter((e) => !bruts.includes(canonique(e.corps)));
          if (perdus.length > 0) defauts.push(`${cle(x)} : ${String(perdus.length)}/2 lot(s) /v1/logs absent(s) de raw_otel (II.8)`);
        }
      }

      // ── 2. argv et environnement de TOUTES les sessions ──
      if (!s.listeBlanche.ok) defauts.push(s.listeBlanche.raison);
      const liste = s.listeBlanche.ok ? s.listeBlanche.elements : [];
      const reference = JSON.parse(fs.readFileSync(ARGV_SANS_T90, 'utf8')) as { argv_par_periode: Record<string, string[]> };
      const normaliser = (argv: string[]): string[] => {
        const out: string[] = [];
        for (let i = 0; i < argv.length; i += 1) {
          const a = argv[i] as string;
          if (a === '--verbose') continue;
          out.push(a);
          if (a === '--output-format') {
            out.push('<format>');
            i += 1;
          } else if (a === '--allowedTools' && i + 1 < argv.length) {
            // EVOLUTION TRACEE (ADR-027 decision 5, T91 II.7) : l'ajout EXACT de
            // `Task` (une occurrence) a la liste d'outils est la seule difference
            // admise ; toute autre difference de la valeur reste un ecart.
            const outils = (argv[i + 1] as string).split(',');
            const k = outils.indexOf('Task');
            if (k >= 0) outils.splice(k, 1);
            out.push(outils.join(','));
            i += 1;
          }
        }
        return out;
      };
      // EVOLUTION TRACEE SC-011 : `--tools` une fois, valeur = celle de
      // `--allowedTools` de la meme session ; retire avant comparaison.
      const sansTools = (argv: string[], et: string): string[] => {
        const iT = argv.flatMap((v, k) => (v === '--tools' ? [k] : []));
        const allowed = argv.flatMap((v, k) => (v === '--allowedTools' ? [argv[k + 1] ?? null] : []));
        const k = iT[0];
        if (iT.length !== 1 || k === undefined || k + 1 >= argv.length) {
          defauts.push(`${et} : ${String(iT.length)} occurrence(s) de --tools avec valeur, attendu exactement 1 (SC-011)`);
          return argv;
        }
        if (allowed.length !== 1 || argv[k + 1] !== allowed[0]) {
          defauts.push(`${et} : --tools ${rendu(argv[k + 1])} n'est pas la valeur de --allowedTools ${rendu(allowed)} (SC-011)`);
          return argv;
        }
        return [...argv.slice(0, k), ...argv.slice(k + 2)];
      };
      for (const x of s.sessions) {
        const et = cle(x);
        // argv
        const ref = reference.argv_par_periode[String(x.periode)];
        if (ref === undefined) defauts.push(`${et} : aucun argv de reference sans T90 pour la periode ${String(x.periode)}`);
        else {
          const a = normaliser(sansTools(x.argv, et));
          const b = normaliser(ref);
          if (rendu(a) !== rendu(b)) {
            let i = 0;
            while (i < a.length && i < b.length && a[i] === b[i]) i += 1;
            defauts.push(`${et} : argv different de celui sans T90 hors --output-format et --verbose (premier ecart a l'argument ${String(i)} : ${court(rendu(a[i]), 120)} au lieu de ${court(rendu(b[i]), 120)})`);
          }
        }
        const formats = x.argv.flatMap((v, i) => (v === '--output-format' ? [x.argv[i + 1]] : []));
        if (rendu(formats) !== rendu(['stream-json'])) defauts.push(`${et} : --output-format ${rendu(formats)}, attendu ["stream-json"]`);
        const verbeux = x.argv.filter((v) => v === '--verbose').length;
        if (verbeux !== 1) defauts.push(`${et} : --verbose present ${String(verbeux)} fois, attendu 1`);
        // environnement
        const parent = s.envs[x.run];
        if (parent === undefined || liste.length === 0) continue;
        const attendus = new Map<string, string>();
        for (const [k, v] of Object.entries(parent)) {
          if (v === undefined || VARIABLES_PROPRES_A_LA_SESSION.includes(k)) continue;
          if (admis(k, liste) && !interdit(k)) attendus.set(k, sha(v));
        }
        // Strict : aucune exception pour la telemetrie (elle passe par settings.json, II.1).
        const recus = Object.keys(x.env_hash).filter((k) => !VARIABLES_PROPRES_A_LA_SESSION.includes(k));
        const enPlus = recus.filter((k) => !attendus.has(k));
        const enMoins = [...attendus.keys()].filter((k) => !(k in x.env_hash));
        const changees = recus.filter((k) => attendus.has(k) && attendus.get(k) !== x.env_hash[k]);
        if (enPlus.length > 0 || enMoins.length > 0 || changees.length > 0) {
          const telemetrie = enPlus.filter(variableOtel);
          const indice = telemetrie.length > 0 ? ` — telemetrie posee dans l'environnement ${rendu(Object.fromEntries(telemetrie.map((k) => [k, x.env_clair[k] ?? '?'])))} au lieu de la cle env de $CLAUDE_CONFIG_DIR/settings.json` : '';
          defauts.push(`${et} : environnement different de celui sans T90 (en plus ${rendu(enPlus)}, en moins ${rendu(enMoins)}, valeur changee ${rendu(changees)})${indice}`);
        }
        const absentes = VARIABLES_PROPRES_A_LA_SESSION.filter((k) => !(k in x.env_hash));
        if (absentes.length > 0) defauts.push(`${et} : variable(s) de T78/T89 absente(s) ${rendu(absentes)}`);
      }
      // settings.json de CLAUDE_CONFIG_DIR (II.1), pour toutes les sessions, liste blanche lue ou non.
      for (const x of s.sessions) defauts.push(...defautsDeReglages(x));
      aucunDefaut(defauts, 'trois-echecs-nommes-distincts-donnees-brutes-aucune-ligne-silencieuse-argv-et-env-inchanges-telemetrie-par-settings-json');
    },
    CASE_TIMEOUT_MS,
  );
});
