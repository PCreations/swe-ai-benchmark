# SC-007 — Élargir le gel à une quatrième racine, `acceptance/reference-platform-xl`

    statut : RESOLU — par l'ADR-024, accepté par le mandant le 04/11/2026
             (« 3 cellules, 40 000 lignes, ouvre l'ADR-024 et lance »), qui
             prévoit des « flux de fond et leurs réponses attendues gelés dans
             la racine `acceptance/reference-platform-xl` » (T83)
    ouvert : 04/11/2026
    porte  : docs/FROZEN_ROOTS.json

## Pourquoi un SPEC_CONFLICT

`docs/FROZEN_ROOTS.json` dit : « Le modifier après le gel exige un
SPEC_CONFLICT ouvert : il invalide les 44 attestations. » Ce document est
cette trace, sur le modèle de SC-005 et SC-006.

## Ce qui change

La déclaration **élargit** le périmètre gelé ; elle ne retire rien :

- `acceptance/reference`, `acceptance/reference-long` et
  `acceptance/reference-platform` sont inchangées, octet pour octet, et gardent
  leur oid ;
- `acceptance/reference-platform-xl` est en zone REFERENCE de
  `verification/ownership.json` (seul le rôle fixture-transcriber l'écrit) ;
  elle est déclarée dans `docs/FROZEN_ROOTS.json` avec l'oid constaté au commit
  qui l'a produite (ec9a063) : 580 flux de fond sur 10 modules, produits par la
  mise en œuvre de référence du fond (`bases/f-platform-xl/reference`) et
  reproduits exactement par la base Q+, écrite indépendamment à partir de la
  seule documentation (ADR-024, décision 3).

## Effet

Toutes les attestations sont re-périmées par le changement de
`docs/FROZEN_ROOTS.json` ; elles sont re-prouvées par `bench accept`, comme
après tout changement de registre. Toute modification ultérieure de
`acceptance/reference-platform-xl` exige un nouveau SPEC_CONFLICT.
