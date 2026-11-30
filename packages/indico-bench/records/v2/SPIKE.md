# v2 feasibility spike (2026-11-30, no model calls)

At the pinned commit: `npm ci` 27 s (from npm's cache), web assets (`build-assets.py indico --dev`) 72 s, 120 MB;
deployment (`bench/deploy.py`: database, indico.conf, translations, `indico db prepare`, seed data, SMTP catcher,
`indico run`) about 30 s. Playwright logs in as the seeded manager and opens the event's registration management page
(`spike-regforms.png`). Deployment time per QA round: ~30 s, plus ~70 s when the agent changed client code.

QA from the sandbox: the QA agent's Bash has its own network and reaches the deployment only through the sandbox's
proxy, which refuses loopback addresses. So the deployment listens on the Docker bridge address (172.17.0.1), is
named `indico-qa.test` in the host's /etc/hosts (the only domain the QA's sandbox allows), and `indico run --url`
sets BASE_URL to that name. `bench/qa_browser.js` launches Chromium through the proxy with its credentials. A probe
QA session (Sonnet 5.5, $0.03) logged in as the manager and screenshotted the registration page
(`spike-qa-shot.png`); github.com refused, /srv/bench and /home invisible.
