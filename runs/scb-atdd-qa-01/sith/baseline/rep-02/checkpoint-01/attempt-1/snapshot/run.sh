#!/bin/bash
# usage: run.sh file line col [extra]
.venv/bin/python sith.py complete "$@"; echo "[exit $?]"
