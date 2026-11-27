# Acceptance testing skills (four-layer model)

Two Claude Code skills that work as a pair, based on Dave Farley's acceptance-testing model
(Test Case → DSL → Protocol Driver → System Under Test):

- **`acceptance-testing`** — the design reasoning: why four layers, what/how separation, DAMP,
  the three isolation levels, concluding events instead of sleeps, and the pattern lineage.
- **`coding-acceptance-tests`** — the TypeScript how-to, as a resumable workflow with a gate
  after each step: the shared DSL over a driver contract, one protocol driver per channel, runner
  bindings, defaults, aliasing, and polled waits. It ships the full source of its support kit in
  `references/support-kit.md`.

The two skills link to each other, so install both.

## Install

Copy both folders into a skills directory:

- for one project: `<repo>/.claude/skills/`
- for every project: `~/.claude/skills/`

`coding-acceptance-tests` keeps its progress in
`<repo>/.claude/work/coding-acceptance-tests/acceptance-tests.json`: add `.claude/work/` to your
`.gitignore`.
