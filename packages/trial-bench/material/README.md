# Trial bench: material

An anonymised, web-only product backlog used as a long benchmark chain: a platform that follows
patients enrolled in clinical studies (study set-up, enrolment, scheduled questionnaires, signals,
practitioner review). Built from an empty NestJS (TypeScript) repository: an HTTP API plus a
back-office, a practitioner web app and a patient web app.

- `tickets/T001.md` to `T140.md`: delivered in id order; each relies only on earlier tickets.
  Eight of them are change requests (`Kind: change request`): the team revises a behaviour an earlier
  ticket specified, after later tickets were built on it. These revisions follow the product's real history.
- `reference/catalogue.md`: the seeded clinical catalogue the tickets point to.
- `GLOSSARY.md`: the shared vocabulary (entities, roles, statuses, rules) and the ticket that introduces each term.
- `INDEX.md`: the list of tickets by group.

Names of organisations, studies, programmes and instruments are fictitious; question wording is invented.
