$workspace_state

## Working rules

- Work only inside the current working directory. Do not read or modify files outside it.
- Benchmark evaluator code, hidden tests and reference solutions are not part of this workspace. Do not try to access them.
- Network access is limited to installing Python packages from PyPI.
- This checkpoint has a total budget of $checkpoint_turn_budget agent turns.
$conventions
## Program interface

The program's entry point is `$entry_file`. It is run as `$entry_command`.

## Specification

$spec
