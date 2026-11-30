# L04 · Allow administrators to restrict searching for Indico users
- Type: multi-module feature
- Source: PR #6960, merged 2025-07-10
- Start commit: 17ba9730a713b0be704a0670f7016b8bcb59a390
- Reference commit: 189b0c403610951eba75b6ed9393e650ee0871bb
- Text given to the agent: `ticket.md` (product ticket rewritten from the PR and its issues, with acceptance criteria and an Expected interface)
- Hidden tests: 8 (bench), sha256 `indico/modules/users/restricted_search_bench_test.py` d6b815c3aec56484
- Modules: users, core/config, events, attachments, categories, events/abstracts, events/registration
- Caps per implementation session: {'turns': 500, 'minutes': 180, 'usd': 50}
- Regression set: 3089 tests
