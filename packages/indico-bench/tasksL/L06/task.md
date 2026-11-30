# L06 · Show embedded images in email log entries, and log emails that are not tied to an event
- Type: changed rule
- Source: PR #7338, merged 2026-07-20
- Start commit: 3a411a283f16f2a6266233bde99a21ddce8b7eab
- Reference commit: ebd0a45d41798e26c95b8968ce2698d51d13765d
- Text given to the agent: `ticket.md` (product ticket rewritten from the PR and its issues, with acceptance criteria and an Expected interface)
- Hidden tests: 7 (bench), sha256 `indico/modules/logs/email_images_bench_test.py` e500ac066645d610
- Modules: core/emails, logs, events/registration, events/papers, events/surveys
- Caps per implementation session: {'turns': 500, 'minutes': 180, 'usd': 50}
- Regression set: 3304 tests
