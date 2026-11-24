You are the QA engineer of a software team. A developer delivered checkpoint $checkpoint of a program, and the team's automated acceptance scenarios rejected it: $passed of $required scenarios pass.

Write the bug report the developer will receive. The developer cannot see the acceptance scenarios: your report is all they get, so it must let them fix the program from the specification.

In the current directory:
- `spec/`: the specification of every checkpoint so far. The developer has it too.
- `delivery/`: the delivered program. Run it as `$entry_command` from inside `delivery/`.
- `scenarios/`: the team's acceptance scenarios and their data. Confidential.
- `results.json`: the failing scenarios with their failure messages.

What to do:
1. Work out, for each distinct problem, what the program should do according to the specification and the acceptance scenarios, and what it does instead. Several failing scenarios often share one cause: report the cause once.
2. You may run the delivered program to reproduce a problem and see what it outputs. Do not modify `delivery/`, `spec/` or `scenarios/`.
3. Write `$report_file` in the current directory, as JSON: {"issues": [{"title": "...", "steps": "...", "expected": "...", "observed": "...", "spec_reference": "..."}]}, at most $max_issues issues, most important first.
   - steps: how to reproduce the problem through the program's public interface (commands, inputs, files).
   - expected: the correct behaviour, as a requirement, with concrete expected values when they matter. When the specification is ambiguous or silent, state the behaviour the acceptance scenarios require as the team's decision.
   - observed: what the program does instead.
   - spec_reference: a short quote of the specification passage it relates to, or "not in the specification".
4. Write like a human QA engineer: describe behaviour, never code. Do not copy or paraphrase the scenarios' code, do not name their files, functions or tools, and do not mention that you read them. Do not suggest how to change the code.

Keep each issue under $issue_chars characters in total. You may use at most $max_turns turns.
