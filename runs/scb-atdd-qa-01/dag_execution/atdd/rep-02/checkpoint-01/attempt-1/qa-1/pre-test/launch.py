"""Entry point for the pipeline runner CLI."""
import sys

from pipeline_runner.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
