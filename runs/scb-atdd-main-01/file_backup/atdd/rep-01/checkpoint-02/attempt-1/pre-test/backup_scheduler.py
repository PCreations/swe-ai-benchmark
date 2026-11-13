#!/usr/bin/env python3
"""Single-run, CLI-driven backup scheduler (simulation only).

Reads a YAML schedule, determines which jobs are due within a time window,
simulates running them (file selection with exclusion rules) and writes the
event history to stdout as JSON Lines.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MOUNT_PREFIX = "mount://"


class ScheduleError(Exception):
    pass


# --------------------------------------------------------------------- output

def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n")


# ------------------------------------------------------------------- time utils

def parse_now(value: str) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ScheduleError(f"invalid --now value: {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return floor_minute(dt)


def floor_minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def format_local(dt: datetime) -> str:
    offset = dt.utcoffset() or timedelta(0)
    base = dt.strftime("%Y-%m-%dT%H:%M:%S")
    if offset == timedelta(0):
        return base + "Z"
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"{base}{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}"


def parse_hhmm(value) -> time:
    text = str(value).strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if not m:
        raise ScheduleError(f"invalid 'at' time: {value!r}")
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        raise ScheduleError(f"invalid 'at' time: {value!r}")
    return time(hour, minute)


def localize(naive: datetime, tz: ZoneInfo) -> datetime:
    """Attach tz to a naive local datetime and normalise via UTC round-trip."""
    return naive.replace(tzinfo=tz).astimezone(timezone.utc).astimezone(tz)


# ------------------------------------------------------------------- triggers

def first_trigger(when: dict, tz: ZoneInfo, start: datetime, end: datetime):
    """Return the first trigger (as tz-aware local datetime) in [start, end], or None."""
    kind = when.get("kind")
    if kind == "once":
        at = when.get("at")
        if isinstance(at, datetime):
            naive = at.replace(tzinfo=None) if at.tzinfo is None else at.astimezone(tz).replace(tzinfo=None)
        else:
            try:
                parsed = datetime.fromisoformat(str(at).strip())
            except ValueError as exc:
                raise ScheduleError(f"invalid once 'at': {at!r}") from exc
            naive = parsed.astimezone(tz).replace(tzinfo=None) if parsed.tzinfo else parsed
        trig = localize(floor_minute(naive), tz)
        return trig if start <= trig <= end else None

    if kind not in ("daily", "weekly"):
        raise ScheduleError(f"unknown kind: {kind!r}")

    at = parse_hhmm(when.get("at"))
    days = None
    if kind == "weekly":
        raw = when.get("days") or []
        if isinstance(raw, str):
            raw = [raw]
        days = set()
        for d in raw:
            key = str(d).strip().lower()[:3]
            if key not in DAY_NAMES:
                raise ScheduleError(f"invalid day: {d!r}")
            days.add(DAY_NAMES.index(key))

    local_start = start.astimezone(tz).date() - timedelta(days=1)
    local_end = end.astimezone(tz).date() + timedelta(days=1)
    day: date = local_start
    while day <= local_end:
        if days is None or day.weekday() in days:
            trig = localize(datetime.combine(day, at), tz)
            if start <= trig <= end:
                return trig
        day += timedelta(days=1)
    return None


# ------------------------------------------------------------------- globbing

def glob_to_regex(pattern: str) -> re.Pattern:
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # collapse runs of '*'
                j = i
                while j < n and pattern[j] == "*":
                    j += 1
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")  # zero or more directories
                    i = j + 1
                elif at_seg_start and j == n and i > 0:
                    out.append(".*")  # 'dir/**' -> everything below
                    i = j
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
                neg = False
                if body and body[0] in "!^":
                    neg = True
                    body = body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[^/" + body + "]" if neg else "(?!/)[" + body + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out), re.DOTALL)


def first_match(path: str, compiled):
    for pat, rx in compiled:
        if rx.fullmatch(path):
            return pat
    return None


# ------------------------------------------------------------------- files

def resolve_source(source, mount: Path) -> Path:
    src = str(source if source is not None else MOUNT_PREFIX)
    if src.startswith(MOUNT_PREFIX):
        rel = src[len(MOUNT_PREFIX):].strip("/")
    else:
        rel = src.strip("/")
    return mount / rel if rel else mount


def list_files(root: Path):
    files = []
    if not root.is_dir():
        return files
    for dirpath, dirnames, filenames in os.walk(root):
        for name in filenames:
            full = Path(dirpath) / name
            files.append(full.relative_to(root).as_posix())
    files.sort()
    return files


# ------------------------------------------------------------------- main

def run(args) -> int:
    with open(args.schedule, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ScheduleError("schedule must be a mapping")
    tz_name = data.get("timezone") or "UTC"
    tz_name = str(tz_name)
    try:
        tz = ZoneInfo(tz_name)
    except Exception as exc:
        raise ScheduleError(f"unknown timezone: {tz_name!r}") from exc
    jobs = data.get("jobs") or []
    if not isinstance(jobs, list):
        raise ScheduleError("'jobs' must be a list")

    now = parse_now(args.now)
    try:
        duration = float(args.duration)
    except ValueError as exc:
        raise ScheduleError(f"invalid --duration: {args.duration!r}") from exc
    end = floor_minute(now + timedelta(hours=duration))

    emit({"event": "SCHEDULE_PARSED", "timezone": tz_name, "jobs_total": len(jobs)})

    due = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        enabled = job.get("enabled", True)
        if enabled is False:
            continue
        when = job.get("when") or {}
        trig = first_trigger(when, tz, now, end)
        if trig is not None:
            due.append((str(job.get("id")), job, trig))
    due.sort(key=lambda t: t[0])

    mount = Path(args.mount)
    for job_id, job, trig in due:
        kind = (job.get("when") or {}).get("kind")
        emit({"event": "JOB_ELIGIBLE", "job_id": job_id, "kind": kind,
              "now_local": format_local(trig)})
        patterns = [str(p) for p in (job.get("exclude") or [])]
        compiled = [(p, glob_to_regex(p)) for p in patterns]
        emit({"event": "JOB_STARTED", "job_id": job_id, "exclude_count": len(patterns)})
        selected = excluded = 0
        for rel in list_files(resolve_source(job.get("source"), mount)):
            pat = first_match(rel, compiled)
            if pat is None:
                selected += 1
                emit({"event": "FILE_SELECTED", "job_id": job_id, "path": rel})
            else:
                excluded += 1
                emit({"event": "FILE_EXCLUDED", "job_id": job_id, "path": rel, "pattern": pat})
        emit({"event": "JOB_COMPLETED", "job_id": job_id, "selected": selected,
              "excluded": excluded})
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Simulated backup scheduler")
    parser.add_argument("--schedule", required=True)
    parser.add_argument("--now", required=True)
    parser.add_argument("--duration", default="24")
    parser.add_argument("--mount", default=".")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except (ScheduleError, OSError, yaml.YAMLError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
