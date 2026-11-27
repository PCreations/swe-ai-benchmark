# SC-013 — Le /tmp littéral du candidat est-il isolé entre sessions ?

    statut : RESOLU — /tmp propre a chaque session, decide par le mandant le
             19/11/2026 (« /tmp privé par session »), avant l'expérience
             F-PLATFORM-NET
    ouvert : 18/11/2026
    porte  : packages/agents/src/index.ts (launchClaudeCliPeriod : espace de
             noms de montage de la session, signature git de l'hote retiree),
             acceptance/T89.spec.ts (II.7, A1, A3),
             acceptance/fixtures/claude-cli/t89-tmpdir-derive.mjs,
             verification/mutants/T89.json (M8)

## Les faits

Passage de variance F-PLATFORM-NET (`f-platform-net-var`, 9 trajectoires,
16–18/11/2026).

- T89 donne à chaque session `TMPDIR`, `TMP` et `TEMP` sur un dossier qui lui
  est propre. Mais les candidats écrivent aussi en **chemin littéral** dans
  `/tmp`, dans leurs commandes Bash : `/tmp/all.log`, `/tmp/all.sh`,
  `/tmp/apply_p19.py`, `/tmp/p24.log`, `/tmp/gen.mjs`, et un dossier
  `/tmp/rp` dont le `node_modules` est un lien vers l'espace d'une autre
  trajectoire.
- 339 entrées de premier niveau de `/tmp` ont été créées ou modifiées pendant
  le passage. Une partie vient de l'infrastructure, une partie des candidats ;
  les noms génériques (`all.log`, `out.txt`) se recouvrent d'une trajectoire à
  l'autre.
- Une trajectoire pouvait donc lire, réutiliser ou écraser les fichiers d'une
  autre : l'isolation promise par le pré-enregistrement (T78, T89) n'était pas
  complète.
- En corrigeant, un second défaut est apparu : le candidat hérite de
  `HOME=/root`, donc de la configuration git **globale** de l'hôte, qui signe
  chaque commit avec l'identité et le programme de signature de
  l'orchestrateur (`gpg.ssh.program=/tmp/code-sign`). Les commits des
  candidats étaient signés par l'orchestrateur.

## Décision

1. **/tmp propre à la session.** Chaque session `claude -p` du candidat tourne
   dans un espace de noms de montage privé (`unshare --mount --propagation
   private`) où `/tmp` est `<dossier de session T89>.tmp` : sous l'espace de
   travail, hors de l'arbre suivi, créé vide avant la session, retiré après
   (et, au plus tard, par le balayage de T89 avant la session suivante).
   - Rien de ce que la session écrit sous `/tmp` n'atteint l'hôte ; elle ne
     voit rien du `/tmp` de l'hôte.
   - Exceptions : les chemins que le banc transmet lui-même (cwd,
     `CLAUDE_CONFIG_DIR`, dossier de T89, chemins absolus sous `/tmp` des
     valeurs de son environnement) restent joignables par leur entrée de
     premier niveau. En production aucun ne vit sous `/tmp`.
   - L'environnement reste exactement celui de T78/T89 (`PWD` et `OLDPWD`
     neutralisés).
   - Si l'espace de noms ne peut pas être monté, la session n'est pas lancée
     (`/tmp propre a la session indisponible`) : jamais de repli sur le `/tmp`
     de l'hôte.
2. **Signature git.** Le banc pose `commit.gpgsign=false` et
   `tag.gpgsign=false` dans la configuration **locale** de l'espace. Les
   commits du candidat ne sont plus signés par l'orchestrateur.
3. **T89.** Alinéa II.7 : le faux candidat écrit en chemin littéral
   `/tmp/<étiquette>-litteral.txt` et `-litdossier/sous/x.txt`, les relit, et
   note s'il voit une sentinelle que la suite pose dans le `/tmp` de l'hôte.
   A1 et A3 exigent : rien dans le `/tmp` de l'hôte, relecture réussie,
   sentinelle invisible, aucun nom littéral au terme sous la racine des
   espaces. La précondition « chaque session committe elle-même » couvre la
   signature.
4. **Mutant M8.** Lancer la session sans `/tmp` propre fait rougir A1 et A3
   (mesuré à 7062a91e).

## Hors champ

- Les processus que la porte de QA ou la notation lancent (`npm start` du
  service candidat) gardent le `/tmp` de l'hôte : T89 ne vise que les
  sessions `claude -p`.
- Les fichiers déjà laissés dans le `/tmp` de l'hôte par les passages court
  et de variance : ils ne sont plus visibles des sessions.

## Conséquence pour l'expérience

Le passage court et le passage de variance restent hors analyse. Le passage
de variance a tourné sans `/tmp` propre ; R (= 10) est conservé, la correction
n'ayant pas d'effet attendu sur la variance des coûts. L'expérience tourne avec
la correction.
