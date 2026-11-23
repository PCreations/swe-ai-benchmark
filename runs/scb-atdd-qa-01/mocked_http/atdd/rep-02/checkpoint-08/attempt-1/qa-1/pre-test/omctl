#!/usr/bin/env python3
"""omctl: remote admin CLI for hmock.

Usage:
    python omctl.py push [-d DIR] [-u URL] [-k SET_KEY]
    python omctl.py delete -k SET_KEY [-u URL]

Equivalent to `python hmock.py omctl ...`.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from hmock import omctl_main  # noqa: E402


def main(argv=None):
    return omctl_main(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
