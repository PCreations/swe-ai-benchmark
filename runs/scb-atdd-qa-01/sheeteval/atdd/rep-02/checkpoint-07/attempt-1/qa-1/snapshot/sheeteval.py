#!/usr/bin/env python3
"""sheeteval - grade a submission workbook against an annotated answer key."""
from __future__ import annotations

import argparse
import os
import sys

from sheeteval_lib.grader import FatalError, Options, Reporter, grade
from sheeteval_lib.html_report import render_html
from sheeteval_lib.render import render_number


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sheeteval", description=__doc__)
    p.add_argument("answer_key", help="answer-key workbook (.xlsx)")
    p.add_argument("submission", help="submission workbook (.xlsx)")
    p.add_argument("--score-file", dest="score_file", help="write earned score to this file")
    p.add_argument("--report-file", dest="report_file", help="write a detailed text report to this file")
    p.add_argument("--html-file", dest="html_file", help="write a standalone HTML report to this file")
    p.add_argument("--detailed", action="store_true", help="stream the detailed report to stdout")
    p.add_argument("--debug", "-d", action="store_true", help="print stack traces on errors")
    p.add_argument("--log", "-l", action="store_true", help="per-rule diagnostic lines on stderr")
    p.add_argument("--quiet-warnings", dest="quiet_warnings", action="store_true",
                   help="suppress warning messages")
    p.add_argument("--check-mode", "-C", dest="check_mode", action="store_true",
                   help="report rule outcomes as pass/fail checks")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        for label, path in (("answer key", args.answer_key), ("submission", args.submission)):
            if not os.path.isfile(path):
                raise FatalError(f"{label} file not found: {path}")
        opts = Options(log=args.log, quiet_warnings=args.quiet_warnings,
                       detailed=args.detailed, collect_report=bool(args.report_file),
                       check_mode=args.check_mode)
        # In check mode the full check output (ending with the assignment
        # summary) is streamed with --detailed; otherwise only the summary
        # is printed below.
        reporter = Reporter(opts)
        earned, maximum = grade(args.answer_key, args.submission, opts, reporter)
        if args.report_file:
            try:
                with open(args.report_file, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write("".join(line + "\n" for line in reporter.report_lines))
            except OSError as exc:
                raise FatalError(f"cannot write report file {args.report_file}: {exc.strerror or exc}") from exc
        if args.check_mode:
            if not args.detailed:
                sys.stdout.write(f"Total: {earned} / {maximum} passed\n")
        else:
            sys.stdout.write(f"Assignment Score: {render_number(earned)} / {render_number(maximum)}\n")
        sys.stdout.flush()
        if args.score_file:
            try:
                with open(args.score_file, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write((str(earned) if args.check_mode else render_number(earned)) + "\n")
            except OSError as exc:
                raise FatalError(f"cannot write score file {args.score_file}: {exc.strerror or exc}") from exc
        if args.html_file:
            document = render_html(reporter.html_sheets, reporter.html_total, args.check_mode)
            try:
                with open(args.html_file, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(document)
            except OSError as exc:
                raise FatalError(f"cannot write HTML file {args.html_file}: {exc.strerror or exc}") from exc
        return 0
    except FatalError as exc:
        if args.debug:
            import traceback
            traceback.print_exc(file=sys.stderr)
        else:
            sys.stderr.write(f"Error: {exc}\n")
        return 1
    except Exception as exc:  # unexpected runtime failure
        if args.debug:
            import traceback
            traceback.print_exc(file=sys.stderr)
        else:
            msg = str(exc) or exc.__class__.__name__
            sys.stderr.write(f"Error: {msg}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
