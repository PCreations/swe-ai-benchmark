#!/usr/bin/env python3
"""Single-run, CLI-driven backup scheduler (simulation only).

Parses a YAML schedule, determines which jobs are due in the window
[--now, --now + --duration] (inclusive, minute resolution), simulates
running them against the files under --mount and writes the event
history to stdout as compact JSON Lines.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

import yaml

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MOUNT_PREFIX = "mount://"


class ScheduleError(Exception):
    pass


class _ScheduleLoader(yaml.SafeLoader):
    """SafeLoader where only true/false (YAML 1.2 style) are booleans.

    YAML 1.1 would turn unquoted `on`, `off`, `yes`, `no` into booleans,
    which breaks job ids such as `on`.
    """


_ScheduleLoader.yaml_implicit_resolvers = {
    key: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:bool"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_ScheduleLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def emit(out, event: dict) -> None:
    out.write(json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n")


def format_local(dt: datetime) -> str:
    """ISO 8601 with seconds and `Z` or `±HH:MM` offset."""
    s = dt.replace(second=0, microsecond=0).isoformat(timespec="seconds")
    if s.endswith("+00:00"):
        s = s[:-6] + "Z"
    return s


# --------------------------------------------------------------------------
# Time parsing
# --------------------------------------------------------------------------

def parse_now(value: str) -> datetime:
    v = value.strip()
    if v.endswith(("Z", "z")):
        v = v[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(v)
    except ValueError as exc:
        raise ScheduleError(f"invalid --now value: {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(second=0, microsecond=0)


def parse_hhmm(value: Any) -> time:
    if isinstance(value, int) and not isinstance(value, bool):
        # YAML 1.1 sexagesimal: unquoted 03:30 -> 210
        return time(value // 60, value % 60)
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*", str(value))
    if not m:
        raise ScheduleError(f"invalid time of day: {value!r}")
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        raise ScheduleError(f"invalid time of day: {value!r}")
    return time(h, mi)


def parse_once(value: Any, tz) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(value, time(0, 0))
    else:
        v = str(value).strip()
        if v.endswith(("Z", "z")):
            v = v[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(v)
        except ValueError as exc:
            raise ScheduleError(f"invalid once timestamp: {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc).replace(second=0, microsecond=0)


def local_to_utc(d: date, t: time, tz) -> datetime:
    local = datetime.combine(d, t).replace(tzinfo=tz)
    return local.astimezone(timezone.utc).replace(second=0, microsecond=0)


# --------------------------------------------------------------------------
# Scheduling
# --------------------------------------------------------------------------

def first_trigger(job: dict, tz, start: datetime, end: datetime) -> Optional[datetime]:
    """Return the first UTC trigger time of `job` within [start, end]."""
    when = job.get("when") or {}
    kind = str(when.get("kind", "")).lower()

    if kind == "once":
        trig = parse_once(when.get("at"), tz)
        return trig if start <= trig <= end else None

    if kind not in ("daily", "weekly"):
        raise ScheduleError(f"job {job.get('id')!r}: unknown kind {when.get('kind')!r}")

    at = parse_hhmm(when.get("at"))
    days = None
    if kind == "weekly":
        raw_days = when.get("days") or []
        if isinstance(raw_days, str):
            raw_days = [raw_days]
        days = set()
        for name in raw_days:
            key = str(name).strip().lower()[:3]
            if key not in DAY_NAMES:
                raise ScheduleError(f"job {job.get('id')!r}: invalid day {name!r}")
            days.add(DAY_NAMES.index(key))

    d = start.astimezone(tz).date() - timedelta(days=1)
    last = end.astimezone(tz).date() + timedelta(days=1)
    while d <= last:
        if days is None or d.weekday() in days:
            trig = local_to_utc(d, at, tz)
            if start <= trig <= end:
                return trig
        d += timedelta(days=1)
    return None


# --------------------------------------------------------------------------
# Glob matching
# --------------------------------------------------------------------------

@lru_cache(maxsize=None)
def compile_glob(pattern: str) -> re.Pattern:
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                j = i + 2
                while j < n and pattern[j] == "*":
                    j += 1
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")  # zero or more directories
                    i = j + 1
                else:
                    out.append(".*")
                    i = j
            else:
                out.append("[^/]*")
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))
                i += 1
            else:
                body = pattern[i + 1:j]
                neg = body[:1] in ("!", "^")
                if neg:
                    body = body[1:]
                body = body.replace("\\", "\\\\")
                body = body.replace("^", "\\^") if not neg else body
                out.append(("[^/" if neg else "[") + body + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z", re.DOTALL)


def first_match(path: str, patterns: Iterable[str]) -> Optional[str]:
    for p in patterns:
        if compile_glob(p).match(path):
            return p
    return None


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------

def resolve_source(source: Any, mount: str) -> str:
    s = str(source or MOUNT_PREFIX)
    if s.startswith(MOUNT_PREFIX):
        rel = s[len(MOUNT_PREFIX):].strip("/")
        return os.path.join(mount, *rel.split("/")) if rel else mount
    return s


def list_files(root: str) -> list[str]:
    files = []
    if not os.path.isdir(root):
        return files
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        for name in filenames:
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            files.append(rel.replace(os.sep, "/"))
    files.sort()
    return files


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def run(schedule_path: str, now: datetime, duration_hours: float, mount: str, out) -> None:
    with open(schedule_path, "r", encoding="utf-8") as fh:
        doc = yaml.load(fh, Loader=_ScheduleLoader) or {}
    if not isinstance(doc, dict):
        raise ScheduleError("schedule must be a mapping")

    tz_name = doc.get("timezone") or "UTC"
    try:
        tz = ZoneInfo(str(tz_name))
    except Exception as exc:
        raise ScheduleError(f"invalid timezone: {tz_name!r}") from exc

    jobs = doc.get("jobs") or []
    if not isinstance(jobs, list):
        raise ScheduleError("jobs must be a list")

    emit(out, {"event": "SCHEDULE_PARSED", "timezone": str(tz_name), "jobs_total": len(jobs)})

    end = now + timedelta(hours=duration_hours)
    end = end.replace(second=0, microsecond=0)

    due = []
    for job in jobs:
        if not isinstance(job, dict):
            raise ScheduleError("each job must be a mapping")
        if job.get("enabled", True) is False:
            continue
        trig = first_trigger(job, tz, now, end)
        if trig is not None:
            due.append((str(job.get("id")), job, trig))

    due.sort(key=lambda item: item[0])

    for job_id, job, trig in due:
        kind = str(job["when"].get("kind")).lower()
        excludes = [str(p) for p in (job.get("exclude") or [])]
        emit(out, {"event": "JOB_ELIGIBLE", "job_id": job_id, "kind": kind,
                   "now_local": format_local(trig.astimezone(tz))})
        emit(out, {"event": "JOB_STARTED", "job_id": job_id, "exclude_count": len(excludes)})
        selected = excluded = 0
        for path in list_files(resolve_source(job.get("source"), mount)):
            pat = first_match(path, excludes)
            if pat is None:
                selected += 1
                emit(out, {"event": "FILE_SELECTED", "job_id": job_id, "path": path})
            else:
                excluded += 1
                emit(out, {"event": "FILE_EXCLUDED", "job_id": job_id, "path": path,
                           "pattern": pat})
        emit(out, {"event": "JOB_COMPLETED", "job_id": job_id,
                   "selected": selected, "excluded": excluded})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Backup scheduler (simulation)")
    parser.add_argument("--schedule", required=True)
    parser.add_argument("--now", required=True)
    parser.add_argument("--duration", type=float, default=24.0)
    parser.add_argument("--mount", default=".")
    args = parser.parse_args(argv)

    try:
        now = parse_now(args.now)
        if args.duration < 0:
            raise ScheduleError("--duration must be >= 0")
        run(args.schedule, now, args.duration, args.mount, sys.stdout)
    except (ScheduleError, OSError, yaml.YAMLError) as exc:
        sys.stdout.flush()
        print(f"error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
