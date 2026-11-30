# Phase 0 record (2026-11-30)

## Pinned host

- indico/indico `master` at `36d2cd47f7817bbd67b68e712085b71698fb5ab2` (2026-11-27, "Add vulnerability report template").
- Python 3.12.13 (uv), PostgreSQL 14.25 (docker, `compose.yaml`), redis-server 7.0.15 (started by pytest-redis).

## Facts of the plan's section 2, verified

| Fact | Plan | Verified | How |
| --- | --- | --- | --- |
| Stack | Python/Flask/SQLAlchemy + React | Confirmed | `pyproject.toml`, `package.json` |
| Application code | ~213,000 lines | 213,429 lines of Python + JS + JSX + TS + HTML (93,187 + 35,253 + 50,969 + 2,619 + 31,401) | cloc over tracked files under `indico/`, without tests, migrations, translations, vendored htdocs |
| Tests | 361 test files, ~845 test functions | **143** `*_test.py` files, 844 `def test_` functions, **3,408** collected tests | `git ls-files`, `git grep`, pytest |
| Suite duration | 3-4 min (CI) | 175-192 s locally, serial, 3 runs | `bench.baseline` |
| Suite stability | green | 3,407/3,408 pass in all 3 runs; `core/storage/backend_test.py::test_fs_errors` fails every time (expects permission errors; the bench runs as root) and is excluded | `records/phase0/baseline-pin.json` |
| Services | PostgreSQL 14 + Redis, no compose | Confirmed (CI uses a postgres:14 service); `compose.yaml` added here | `.github/workflows/ci.yml` |
| License | MIT | Confirmed | `LICENSE` |
| Merged PRs linked to an issue | 571 | 651 issues are `linked:pr` (search API); the repository API is not reachable from this environment, so the PR side is reconstructed (see `bench/link.py`) | search API |
| Commits changing code and tests since Dec 2024 | 105 | 87 commits on master change app code and a `*_test.py` file (83 of them carry a PR number) | `bench/history.py` |
| Agent benchmarks | none | not re-checked (no web search used) | |

## Isolation of the arms

`bench/isolation.py`, one probe session per arm (Sonnet 5.5, medium), `records/phase0/isolation.json`:

| | A | C | B |
| --- | --- | --- | --- |
| Tools | Bash, Edit, Glob, Grep, Read, Task, Write | same | same + Skill |
| Skills | none | none | acceptance-testing, coding-acceptance-tests |
| Project guide (CLAUDE.md) | none | loaded | loaded |
| MCP servers | none | none | none |
| Hooks | none | none | none |
| Plugins (built into the CLI, same in every arm) | cc-plugin-agents-md, cc-plugin-plugin-authoring, cc-plugin-privacy | same | same |
| Git history | 1 commit, no remote, branch `master` only | same | same |
| github.com from Bash | refused (sandbox, 403) | same | same |
| /home/user (clone with history, bench, hidden tests) | invisible | same | same |
| Served model | claude-sonnet-5-5 only | same | same |
| Cost of the probe | $0.024 | $0.024 | $0.078 |

pytest runs inside the sandbox: 27 tests in 9 s through the PostgreSQL Unix socket, with a private /tmp.
