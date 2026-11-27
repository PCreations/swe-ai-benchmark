# @bench/scenario-en

Read-only English overlay on the frozen French F-PLATFORM-NET scenario. It translates what the candidate reads
(clause texts, clarifications, request wording, OpenAPI descriptions, launch note) and modifies none of the sources:
`packages/oracle`, `packages/scenario`, `packages/activities` and `acceptance/reference-platform-net` are only read
(the contracts after a checksum check against `MANIFEST.json`).

No declared dependency and no root file touched (same convention as `packages/sans-filet`): the bench bricks are
imported by relative path from `packages/{oracle,scenario}/dist`, so the root must be built first.

## Build and test

```sh
pnpm build                                   # at the repository root (builds oracle and scenario)
cd packages/scenario-en
node ../../node_modules/typescript/bin/tsc -p .
node --test test/*.test.mjs                  # 28 tests
```

## API (`dist/index.js`)

| Function | What it returns |
| --- | --- |
| `clauseTextEn(id)` | English text of clause `Pn.Rk`. Throws `TranslationError` if the clause has no translation or if its French text changed since it was translated. |
| `clauseHeadlineEn(id)` | First sentence of the English text (same cut as the bullet of the French ticket). |
| `clauseClarificationsEn(id)` / `clauseClarificationsMarkdownEn(id)` | English clarifications (the `precisions` of the source, printed under « Précisions : » in the French `docs/spec.md`). |
| `verifyOverlay(clauses?)` | Problems of the overlay against a clause source: `missing`, `stale`, `orphan`. Empty when complete and current. |
| `clauseExamplesEn(id)`, `currentExamplesEn(period, ops)`, `clauseOperations(id)`, `exampleBlock(e)` | The examples of the French ticket / `docs/api.md`, read from `renderPlatformPeriodDocs` (not recomputed), wrapper keys renamed `request` / `response`. |
| `diffPeriods(from, to, { key, previouslyDelivered })`, `diffPath(periods)` | The `RequestDiff` between two periods (`from` 0 = nothing delivered): entering, restored (with the leaving clause that had replaced it), leaving (with its replacement), active, routes and topics added / removed. Any direction, any distance. |
| `activeClauseIds(n)`, `routesOfPeriod(n)`, `topicsOfPeriod(n)`, `stepKey(i)` | Building blocks of the difference. |
| `renderRequestEn(diff, { clarifications, examples, paths })` | Markdown text of the request, numbered by step (`T01`…), never naming a period. |
| `openapiEn(n, { label })`, `openapiEnText(n, { label })` | Contract of period `n` with textual fields translated. With `label` (a step key) `info.title` / `info.version` name the request instead of the period. |
| `serviceNoteEn({ apiPath, uiPath, envFile })` | The launch note (`docs/service.md`). |
| `LABELS_EN` | Section titles and set phrases, with the French original in comments. |
| `compareInvariants(fr, en)` | The mechanical fidelity check used by the tests. |

Translations live in `data/clauses.en.json` (`{ source_sha256, en }` per clause) and
`data/clarifications.en.json` (keyed by the SHA-256 of the French sentence). To update one: edit `en` and set
`source_sha256` to `sourceFingerprint(<French text>)`.

### Request content

For a one-period step the request mirrors the French ticket of that period (tested for the 24 periods): same lists of
added / replaced / removed rules, full rule text, same examples. It differs in three deliberate ways: it is numbered
by step; it points to `tracker/`, `docs/api.yaml`, `docs/ui.md`, `docs/service.md` instead of the consolidated
`docs/spec.md` / `docs/api.md`; and it adds the clarifications of each new rule (option `clarifications: false`
removes them), because the French ticket relied on `docs/spec.md` for them. Over a jump or a rollback, per-clause
examples (computed under another rule set) are replaced by an "Up-to-date examples" section computed at the target
period.

### Contract

`sens`, `role`, `cle`, `correlation-id` and `valeur` inside `x-bench-topics`, and `title`, `description`, `summary`
everywhere, are the translated fields. Keys (including French ones such as `x-bench-regles`, `nom`, `forme`,
`en_tetes`) and every other value are unchanged.

## Fidelity check: what was run, and results

1. **Mechanical cross-check (run, in `test/fidelity.test.mjs`).** For each of the 98 clause texts and each of the 112
   clarification occurrences (88 distinct sentences), the language-independent content of the French and of the
   English is extracted and compared as multisets: numbers (after removing thousands separators), number words,
   operators (`->`, `<->`, `>=`, `<=`, `<`, `>`, `=`, `+`, `-`, `x`, `/`), `floor` / `ceil` / `max` / `min`, error
   codes, snake_case identifiers, clause / period / question references, quoted literals, brackets; single-word
   identifiers (`seats`, `booked`, `waiting`…) must not be rarer in English. Result: **0 difference** on 98 clauses
   and 112 clarifications, apart from 7 accepted cases (and two documented glosses undone before comparing: the role gloss "an actor with role 'member'" and "(A > 0)" in P23.R3) that are French homographs of an identifier, not identifiers
   (`date` for « daté / date de » in P14.R1, P22.R2, P23.R3 and in clarifications Q18, Q38; `reserve` for
   « réservé » in P17.R1). The first run reported only artefacts of the checker itself (one regular expression,
   and these homographs); no translation had to be corrected.
2. **Re-reading by the translator (done, partial, not independent).** The clauses carrying thresholds, orders of
   checks, rounding rules and bounds were re-read against the French after translation. It is the same pass that
   wrote the translation and it was not a systematic second reading of all 98 clauses: it is not a blind review.
3. **Independent comparative review (done by a separate reviewer, results applied).** All 98 clause translations
   and all 88 distinct clarification translations were re-read against the French by a reviewer other than the
   translator. It was a side-by-side comparative reading, NOT a blind back-translation. It found no divergence of
   behaviour, 5 ambiguities and a few points of style; all were applied (they are the rows marked or reworded in the
   table below) with the source fingerprints unchanged, and the 28 tests pass after the changes. The OpenAPI
   descriptions, the launch note and `LABELS_EN` were then re-read in the same way by the translator; nothing had to
   be changed there.
4. **Blind back-translation (NOT run).** A back-translation into French by a pass that sees only the English has
   not been done.

## Translation choices

Terminology used throughout: créneau = slot, réservation = booking, place = seat, locataire = tenant, portefeuille =
wallet, facture = invoice, avoir = credit note, mémorisé = stored, rejeu = replay, « à l'identique » = identically,
« sans effet » = with no effect. Identifiers, operation names, error codes, status values and literals are kept as in
the contract.

| Choice | Clauses |
| --- | --- |
| `waiting` is only ever the contract word (the status value, the list field of `get_slot`, the counter of the import response); the prose « en attente », « en file », « file d'attente » is "queued" / "queue", so that prose never looks like the identifier. | P2.R1, P2.R2, P2.R3, P6.R3, P6.R4, P10.R3, P11.R3, P11.R4, P12.R1, P15.R6, P17.R2, P17.R4, P21.R4 |
| « palier » (d'annulation) = "band", because "tier" is the contract word for « niveau » (`set_tier`). « niveau » = "tier". | band: P5.R2, P9.R3, P9.R4; tier: P7.R2, P7.R3, P15.R6, P16.R2, P17.R3, P18.R2, P22.R1 |
| « annulée d'office » = "automatically cancelled" / "automatic cancellation". | P5.R2, P7.R5, P8.R4, P9.R3, P9.R4 |
| « INTEGRALEMENT » = "ENTIRELY", not "IN FULL", to keep the capitalised word FULL for the error code only. | P5.R2 |
| Date placeholders `AAAA` / `JJ` written `YYYY` / `DD` (also inside quoted patterns such as `'INV-<YYYY-MM>-<member_id>'`); `<identifiant>` / `<pseudonyme>` written `<identifier>` / `<pseudonym>`. | P1.R1, P5.R1, P9.R2, P9.R5, P14.R2, P15.R1, P17.R2, P18.R2, P18.R3, P19.R1, P19.R3, P22.R3 |
| Thousands separator and decimal mark: `100 000 000` = `100,000,000`, `0,9125` = `0.9125`. | P7.R1, P8.R1, P15.R1, P15.R3, P15.R4, P15.R5, P16.R1, P20.R1, P20.R3 |
| Names of formula variables that are not contract fields are translated: brut = gross, remise = discount, taux = rate, plafond = ceiling. | P7.R3, P13.R1, P15.R6, P20.R3, P22.R1 |
| « absence » = "no-show" (the field `absences_30d` is unchanged). | P10.R1, P10.R2 |
| The interval `]T - 30 jours, T]` keeps the source notation `]T - 30 days, T]` (open on the left); the sentence that follows states the bounds in words. | P10.R2 |
| « heure murale » = "wall-clock time", « heures d'horloge » = "clock hours", « changement d'heure » = "clock change". | P9.R2, P9.R3, P9.R5 |
| « mois civil local » = "local calendar month", « date civile locale » = "local calendar date", « mois civils » = "calendar months". | P14.R1, P15.R2, P22.R2 |
| « un bloc de seats places consécutives libres » = "a block of N consecutive free seats, N being the booking's seats" (review: the literal "a block of seats consecutive free seats" was ambiguous). | P11.R3, P11.R4, P12.R1 |
| « débarquer / débarquement » = "bump / bumping" (status value `bumped`). | P13.R2, P13.R3, P14.R1, P14.R4, P16.R2, P23.R4 |
| « trop-perçu » = "overpayment"; « titulaire » = "holder", « cédant » = "transferor", « destinataire » = "recipient". | P16.R2, P16.R3, P22.R2, P23.R1, P23.R2, P23.R3, P23.R4 |
| « lignes » = "lines" for invoice lines (field `lines`) and "rows" for report and import rows (field `rows`). | lines: P14.x, P16.R3, P22.R4, P23.R5; rows: P19.R1, P19.R2, P19.R3, P20.R1, P20.R2, P20.R3, P21.R1, P21.R2, P24.R2 |
| A member is referred to with singular "they / their" (« lui-même », « ses propres », « sa carte »). | P4.R3, P8.R1, P14.R5, P14.R6, P15.R4, P18.R1, P18.R3, P23.R1, P23.R2, P23.R4 |
| « à la réservation ou à la promotion » = "at reservation time or at promotion". | P1.R3, P7.R3, P13.R3 |
| « member » / « membre »: membership is always "(not) a member of the tenant"; the role is "an actor with role 'member'" (the quoted literal is a gloss, undone by the fidelity test before comparing). | role: P4.R3, P8.R1, P14.R5, P15.R4, P20.R1, P21.R1, P23.R1, P23.R2, P23.R4, clarifications T70-14, Q56; membership: P10.R3, P14.R5, P15.R4, P23.R1, T70-14 |
| « ne contenant aucun jour weekday » = "containing no date whose ISO day equals weekday". | P5.R1, P9.R5, clarification N-01 |
| « from croissant » = "by ascending value of the from field". | P17.R2 |
| « une réservation payante » = "a non-free booking (A > 0)"; the gloss "(A > 0)" uses the clause's own notation (fee 0 if A = 0). | P23.R3 |
| « les error des lignes rejected » = "the error fields of the rejected rows". | P24.R2, clarification Q58 |
| « décision du mandant du 27/10/2026 » = "decision of the client of 2026-10-27". | P16.R2 |
| A stray `. ;` before `(6)` in the source is written `;`. | P17.R1 |
| Bench-internal references are translated literally and kept: "T75", "the facts of this root", `P8.F31`, `t-q…` example tenants, and the French identifiers `codes_erreur_introduits`, `frais_retenus_cents`. | P20.R3, P21.R3; clarifications T70-02, Q47, Q64, Q65 |
| Clarification Q42: « réservation en LOT, pas une reprise d'historique » = "BATCH booking, not a migration of historical data" ("lot" is reserved for the credit lots of P22.R2). Clarification Q48: « ne reprend pas l'échéance » = "does not inherit the expiry". Clarification Q65: « comme à partir de P9 » = "just as it does from P9 onwards" (the fields already exist at P8). Clarification Q19 of P14.R6: « dès que » = "provided that". Clarification Q38: « Rembourser sur carte » = "Refund to card". | P20.R1, P18.R1 |

## Not covered

- Clause texts and clarifications themselves cite periods ("from P13 onwards") and clause ids are `Pn.Rk`: this is the
  source content, kept. Only the wording around the rules is period-free.
- Example values are those the reference model computed, unchanged, including French-looking identifiers
  (`ex-inconnu`, `ex-annexe`).
- Not translated: the other fragments of the clause source (`contract`, `quantities` formats), the consolidated
  `docs/spec.md` / `docs/api.md`, `correspondance.json`, `topics.json`.
