# SC-012 — Le hook de tests découpe-t-il le corps d'un heredoc en commandes ?

    statut : RESOLU — correctif décidé par l'orchestrateur le 16/11/2026,
             avant le passage de variance (le bras H du passage court reste
             un pilote, hors de l'analyse de H2)
    ouvert : 16/11/2026
    porte  : packages/activities/src/test-hook.ts (découpage en maillons du
             script du hook), acceptance/T91.spec.ts (II.3, A2, A3),
             acceptance/fixtures/claude-cli/t91-plan.json, verification/mutants/T91.json (M17)

## Les faits

Passage court F-PLATFORM-NET (`f-platform-net-court`), bras H, de P1 à P24,
table `bench_test_hook_calls`.

- Le hook a intercepté **90 appels**. Leur colonne `chained_lost` totalise
  **2264 maillons**. 84 appels en ont au moins un, et le plus gros en compte
  **326**.
- Ce sont des commandes qui écrivent des fichiers par heredoc avant de lancer
  les tests. Exemple : `cd …; mkdir -p src test`, puis
  `cat > src/clock.js <<'EOF'` et le code jusqu'à `EOF`, puis `node --test`.
  Le découpage (II.3) ignorait les heredocs. Le corps était coupé sur `;`,
  `|`, `&&`, `||` et les fins de ligne, ce qui donnait des fragments de code
  JavaScript.
- Le message rendu au candidat les citait comme « Commandes chaînées non
  lancées, à lancer à part » : des centaines de fragments qui ne veulent rien
  dire en tant que commandes. La commande entière était bloquée, comme il se
  doit : le fichier n'était pas écrit.
- Le coût du bras H en est probablement gonflé :
  - messages longs ;
  - réécriture des fichiers par le candidat.

  L'ampleur n'est pas mesurée. Les bras T et M n'ont pas de hook et ne sont
  pas touchés.

## Décision

1. **Découpage (II.3).** Un heredoc fait partie du maillon qui l'ouvre, corps
   compris, quand il est ouvert hors guillemets. Formes reconnues : `<<MOT`,
   `<<'MOT'`, `<<"MOT"` et `<<-MOT` ; `<<<` n'en est pas un.
   - Le corps est rattaché à la fin de la ligne d'ouverture. Il va jusqu'à la
     ligne égale au délimiteur, ou à ce délimiteur précédé de tabulations pour
     `<<-`.
   - Il rejoint son maillon, rogné à droite, avec des fins de ligne entre les
     lignes et la ligne délimiteuse comprise.
   - Aucun séparateur n'agit dans le corps.
   - Les séparateurs du reste de la ligne d'ouverture séparent toujours
     (`cat > f <<'EOF' && npm test`).
   - Le reste ne change pas : guillemets, `&&`, `||`, `;`, `|` et fins de ligne
     hors heredoc.
2. **T91.** Deux appels sont ajoutés à la livraison P1 du plan :
   - b4 : `<<'EOF'` sur plusieurs lignes, dont le corps contient `;`, `|`,
     `&&` et `||`, puis `npm test` ;
   - b5 : `<<-FIN && node --test …`, avec un délimiteur tabulé.

   Le découpage de référence de la suite suit II.3. A2 l'exige en valeurs
   écrites en dur. A2 vérifie le message exact, A3 `chained_lost` dans le
   grand livre ; dans le bras sans hook, le fichier du heredoc doit bien être
   écrit (précondition).
3. **Mutant M17.** Retirer la reconnaissance des heredocs fait rougir A2 et
   A3.

## Pourquoi ce n'est pas un affaiblissement

Aucun cas ni aucune assertion n'est retiré. II.3 précise ce qu'est un maillon
pour une syntaxe qu'il ne traitait pas, et le scénario ajoute deux appels.
Un banc qui découpe un heredoc rougit.

## Conséquence pour l'expérience

Le passage court a tourné de P1 à P24 avec le découpage défectueux. Son bras H
reste un pilote non comptable pour H2. La déviation est rapportée dans le
pré-enregistrement.

Le passage de variance et l'expérience tournent avec le correctif.
