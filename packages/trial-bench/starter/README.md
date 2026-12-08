# Clinical follow-up platform

A web platform that follows patients enrolled in clinical studies: back-office users set up
organizations, structures, practitioners and the clinical trials deployed there; practitioners
enrol patients and follow them; patients answer the questionnaires their programs schedule, and the
platform raises signals that practitioners review.

The work arrives as tickets, one at a time.

## Stack

- API: NestJS (`src/`), served under `/api`.
- Web: one React + Vite single-page app (`web/`), built into `dist-web/` and served by the API.
  It holds three applications under three paths: `/back-office`, `/practitioner`, `/patient`.
- Database: SQLite through Prisma (`prisma/schema.prisma`, migrations in `prisma/migrations`).
- Tests: Vitest (`pnpm test`) and Playwright (`pnpm e2e`, which builds nothing: run `pnpm build` first).

There is no network. Every dependency the project may use is already installed; adding a package
that is not in the local store will fail.

## Commands

| Command | What it does |
|---|---|
| `pnpm build` | builds the API (`dist/`) and the web app (`dist-web/`) |
| `pnpm db:migrate` | applies the migrations to `DATABASE_URL` |
| `pnpm db:seed` | runs the seeds (developer-provisioned data); must be idempotent |
| `pnpm start` | starts the built app on `PORT` |
| `pnpm db:generate` | regenerates the Prisma client after a schema change |
| `pnpm typecheck`, `pnpm test`, `pnpm e2e` | checks |

The product is run as: `pnpm build && pnpm db:migrate && pnpm db:seed && pnpm start`, with
`DATABASE_URL`, `PORT` and, for automated tests, `BENCH_TEST_MODE=1`. Keep this working.

## Platform services (`src/platform`)

- **Clock** (`CLOCK`): the only source of the current time. Business code never calls `new Date()`
  or `Date.now()` for the present.
- **Scheduler**: time-driven work (closing windows, reminders, daily e-mails...) is registered as a
  job. A job computes what is due from the clock each time it runs; it never counts its own runs.
- **Outbox**: every e-mail and text message goes through it.
- **PrismaService**: the database client.

With `BENCH_TEST_MODE=1`, `/api/__test` lets automated tests set or advance the clock (which runs
the due jobs) and read the outbox. Never use it from product code.

## Conventions given

- The back-office has no sign-in of its own: anyone who reaches `/back-office` is a back-office
  user, recorded as "Back-office administrator" wherever an author is shown.
- Developer operations (data provisioned without a screen) are seeds run by `pnpm db:seed`, or
  commands documented in `OPERATIONS.md` with how to run them.
- `reference/catalogue.md` is the clinical catalogue the tickets refer to.
