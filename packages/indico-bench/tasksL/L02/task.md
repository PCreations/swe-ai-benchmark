# L02 · Weekly room bookings on several weekdays
- Type: multi-module feature
- Source: PR #5829, merged 2023-10-21
- Start commit: d653902736655524fdfb358d0fa64fe8a2456178
- Reference commit: 7409a9370d1a65bdc896bb8040eef8917cdaa08e
- Text given to the agent: `ticket.md` (product ticket rewritten from the PR and its issues, with acceptance criteria and an Expected interface)
- Hidden tests: 11 (bench), sha256 `indico/modules/rb/controllers/backend/weekday_bookings_bench_test.py` 73b8373c4520d86d
- Modules: rb, core/db
- Caps per implementation session: {'turns': 500, 'minutes': 180, 'usd': 50}
- Regression set: 2732 tests
