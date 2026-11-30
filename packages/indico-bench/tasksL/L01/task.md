# L01 · Access control lists for custom conference menu entries
- Type: multi-module feature
- Source: PR #5670, merged 2023-08-07
- Start commit: e1d1c96c17037ded392c977d7005e6fe0de3c7b0
- Reference commit: d7493cd948020dea489e5a2dd655b2162068539c
- Text given to the agent: `ticket.md` (product ticket rewritten from the PR and its issues, with acceptance criteria and an Expected interface)
- Hidden tests: 8 (bench), sha256 `indico/modules/events/layout/menu_acl_bench_test.py` 6629c8842417d738
- Modules: events/layout, core/protection, events/registration
- Caps per implementation session: {'turns': 500, 'minutes': 180, 'usd': 50}
- Regression set: 2832 tests
