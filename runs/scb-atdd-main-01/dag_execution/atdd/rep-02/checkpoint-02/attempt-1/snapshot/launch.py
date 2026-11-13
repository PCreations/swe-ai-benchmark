#!/usr/bin/env python3
"""Entry point for the pipeline runner CLI."""
import sys

from pipeline.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
