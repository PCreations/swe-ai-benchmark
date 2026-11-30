# L08 · Setting to disable usernames for local accounts (log in with the email address only)
- Type: changed rule
- Source: PR #6751, merged 2025-02-17
- Start commit: 3aae32fbddc35e9c9870982fb36397ee245f1af8
- Reference commit: b5d9fb428f540590fdee83441eea40ae13cb791b
- Text given to the agent: `ticket.md` (product ticket rewritten from the PR and its issues, with acceptance criteria and an Expected interface)
- Hidden tests: 12 (bench), sha256 `indico/modules/auth/local_usernames_bench_test.py` c3aa1e63412139a7
- Modules: auth, users, core/config, cli
- Caps per implementation session: {'turns': 500, 'minutes': 180, 'usd': 50}
- Regression set: 3054 tests
