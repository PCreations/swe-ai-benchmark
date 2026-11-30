# v2 feasibility spike (2026-11-30, no model calls)

At the pinned commit: `npm ci` 27 s (from npm's cache), web assets (`build-assets.py indico --dev`) 72 s, 120 MB;
deployment (`bench/deploy.py`: database, indico.conf, translations, `indico db prepare`, seed data, SMTP catcher,
`indico run`) about 30 s. Playwright logs in as the seeded manager and opens the event's registration management page
(`spike-regforms.png`). Deployment time per QA round: ~30 s, plus ~70 s when the agent changed client code.
