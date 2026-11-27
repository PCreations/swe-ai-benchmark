# Changes to the owner's skills

Source: `atdd-skills-standalone.zip`, provided by the study owner on 27 November 2026.

One change, requested by the owner: when a gate cannot pass because a precondition is
missing (most often the backend module has no in-process substrate), the workflow no longer
records the step `blocked` and stops. It supplies the precondition properly — scaffolding or
migrating the module, or building the missing artifact through the step that owns it — then
re-runs the gate. `blocked` remains as a resumable marker while that work is under way, and as
an outcome only when clearing it is genuinely out of reach.

Files touched: `coding-acceptance-tests/SKILL.md` (how the workflow runs, steps 0 and 3) and
`coding-acceptance-tests/references/workflow-state.md` (recording and resuming a blocked step).
The rule against ad-hoc adapters and mocking frameworks to force GREEN is unchanged.

Second change, requested by the owner: in-memory adapters are simple home-made stubs, not
elaborate fakes — a few lines per outbound port, with nothing that re-implements the real store
or gateway — written once and shared by every test, never rewritten in each test. Files
touched: `coding-acceptance-tests/SKILL.md` (Vocabulary, test loop, step 3) and
`coding-acceptance-tests/references/data-and-isolation.md` (system-level isolation). Step 3 no
longer forbids "ad-hoc adapters"; it forbids a mocking framework and a stub written inside a
test.
