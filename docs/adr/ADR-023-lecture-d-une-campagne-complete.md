# ADR-023 — Lire une campagne complète sans plafond de tampon

    statut : ACCEPTÉ — par le mandant le 03/11/2026 (« Go »), en réponse au
             compte rendu de l'expérience F-PLATFORM qui proposait de corriger
             ce défaut puis de régénérer le rapport du banc sur les données
             existantes
    ouvert : 03/11/2026
    porte  : les lectures PostgreSQL de `bench pilot-conduct` et le rapport
             final d'une campagne
    origine : expérience F-PLATFORM f-platform-exp-1 (480 sessions, 02-03/11/2026)

## Ce que l'expérience a montré

Les 480 sessions de l'expérience ont été persistées et notées. Après la
dernière période, `bench pilot-conduct` relit toutes les sessions `claude -p`
persistées de la campagne en un seul appel `psql`, par `execFileSync`, dont le
tampon de sortie est plafonné par défaut à 1 Mio. Les sorties brutes des 480
sessions occupent environ 2 Mio : la lecture a échoué et la commande s'est
arrêtée sans produire son rapport final, rééchantillonnage de T33 compris. Les
données persistées n'ont pas été touchées. Une campagne de taille ordinaire,
donc, ne peut pas produire son rapport.

## Décision

1. **Aucune lecture du pilote n'est plafonnée à 1 Mio.** Les lectures
   PostgreSQL de `bench pilot-conduct` acceptent une sortie de la taille des
   données persistées de la campagne.
2. **Une campagne terminée produit son rapport sans nouvelle session.**
   Relancé sur une campagne dont toutes les périodes sont notées,
   `bench pilot-conduct` ne lance aucune session, ne modifie aucune ligne
   persistée, et produit son rapport final depuis les lignes persistées. C'est
   ainsi que le rapport de f-platform-exp-1 est régénéré.

## Spécification de la tâche T81

Format calqué sur le cahier. Le bloc est la source verbatim de la carte de spec
de la tâche, et `bench spec-lint` le vérifie contre ce fichier.

**T81 — Le rapport d'une campagne complète**

Dépendances : T79. Livrables : lectures PostgreSQL de `bench pilot-conduct` sans plafond de 1 Mio ; rapport final d'une campagne terminée produit depuis ses lignes persistées, sans nouvelle session.

Acceptation : `T81.A1` quand les sessions `claude -p` persistées d'une campagne F-PLATFORM terminée occupent, lues ensemble, plus de 1 Mio, `bench pilot-conduct` sur cette campagne réussit et produit son rapport final, rééchantillonnage compris ; `A2` relancé sur une campagne dont toutes les périodes sont notées, `bench pilot-conduct` ne lance aucune session, ne modifie aucune ligne persistée, et son rapport porte le même nombre de périodes notées que la base.

Commande : `pnpm verify:task T81`. PostgreSQL, le stockage objet et le faux exécutable `claude` sont requis ; aucun appel réel.
