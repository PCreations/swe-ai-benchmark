"""Helper: Part 5 requires every DSL to start with an `mtl_version` header."""

HEADER = "mtl_version 1.5\n"


def versioned(dsl):
    for line in dsl.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("mtl_version"):
            return dsl
        break
    return HEADER + dsl
