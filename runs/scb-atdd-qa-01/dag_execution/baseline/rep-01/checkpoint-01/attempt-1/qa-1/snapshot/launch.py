#!/usr/bin/env python3
"""Pipeline runner CLI entry point."""
import sys

from pipeline_runner.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
