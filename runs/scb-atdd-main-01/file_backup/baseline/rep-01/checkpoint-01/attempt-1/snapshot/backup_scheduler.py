#!/usr/bin/env python3
"""Single-run backup scheduler (simulation).

Parses a YAML schedule, determines which jobs are due within a time window,
simulates running them (file selection with exclusion rules) and emits an
event history as JSON Lines on stdout.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys

import yaml

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # type: ignore

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MOUNT_PREFIX = "mount://"


class ScheduleError(Exception):
    pass


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def emit(event):
    sys.stdout.write(json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- #
# Time helpers
# --------------------------------------------------------------------------- #
def parse_now(value):
    s = value.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        raise ScheduleError("invalid --now timestamp: %r" % value)
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t


def floor_minute(t):
    return t.replace(second=0, microsecond=0)


def format_local(t):
    off = t.utcoffset()
    base = t.replace(tzinfo=None).isoformat(timespec="seconds")
    if off is None or off == dt.timedelta(0):
        return base + "Z"
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hh, rem = divmod(total, 3600)
    mm = rem // 60
    return "%s%s%02d:%02d" % (base, sign, hh, mm)


def parse_hhmm(value, job_id):
    # YAML 1.1 may parse unquoted 03:30 as sexagesimal integer (210).
    if isinstance(value, bool):
        raise ScheduleError("job %s: invalid 'at' value" % job_id)
    if isinstance(value, int):
        h, m = divmod(value, 60)
        if 0 <= h <= 23:
            return h, m
        raise ScheduleError("job %s: invalid 'at' value %r" % (job_id, value))
    if not isinstance(value, str):
        raise ScheduleError("job %s: invalid 'at' value %r" % (job_id, value))
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*", value)
    if not m:
        raise ScheduleError("job %s: invalid 'at' time %r" % (job_id, value))
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        raise ScheduleError("job %s: invalid 'at' time %r" % (job_id, value))
    return h, mi


def parse_once(value, tz, job_id):
    if isinstance(value, dt.datetime):
        t = value
    elif isinstance(value, dt.date):
        t = dt.datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith("Z") or s.endswith("z"):
            s = s[:-1] + "+00:00"
        try:
            t = dt.datetime.fromisoformat(s.replace(" ", "T", 1) if "T" not in s else s)
        except ValueError:
            raise ScheduleError("job %s: invalid 'at' timestamp %r" % (job_id, value))
    else:
        raise ScheduleError("job %s: invalid 'at' timestamp %r" % (job_id, value))
    if t.tzinfo is None:
        t = t.replace(tzinfo=tz)
    else:
        t = t.astimezone(tz)
    return floor_minute(t)


def local_at(date, h, m, tz):
    """Build a tz-aware local datetime; returns None if it doesn't exist (DST gap)."""
    t = dt.datetime(date.year, date.month, date.day, h, m, tzinfo=tz)
    # Round-trip through UTC to detect non-existent local times.
    rt = t.astimezone(dt.timezone.utc).astimezone(tz)
    if (rt.hour, rt.minute) != (h, m) or rt.date() != date:
        return None
    return t


# --------------------------------------------------------------------------- #
# Glob matching
# --------------------------------------------------------------------------- #
_glob_cache = {}


def glob_to_regex(pattern):
    if pattern in _glob_cache:
        return _glob_cache[pattern]
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # collapse consecutive stars
                j = i
                while j < n and pattern[j] == "*":
                    j += 1
                at_start = i == 0 or pattern[i - 1] == "/"
                if at_start and j < n and pattern[j] == "/":
                    # "**/" -> zero or more directories
                    out.append("(?:[^/]*/)*")
                    i = j + 1
                else:
                    out.append(".*")
                    i = j
                continue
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
                continue
            body = pattern[i + 1:j]
            neg = False
            if body and body[0] in "!^":
                neg = True
                body = body[1:]
            body = body.replace("\\", "\\\\")
            if body.startswith("^"):
                body = "\\" + body
            body = body.replace("[", "\\[")
            out.append(("[^/%s]" % body) if neg else ("[%s]" % body))
            i = j + 1
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            i += 2
        else:
            out.append(re.escape(c))
            i += 1
    rx = re.compile("(?s:" + "".join(out) + r")\Z")
    _glob_cache[pattern] = rx
    return rx


def first_match(path, patterns):
    for p in patterns:
        if glob_to_regex(p).match(path):
            return p
    return None


# --------------------------------------------------------------------------- #
# Schedule parsing
# --------------------------------------------------------------------------- #
def load_schedule(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except OSError as e:
        raise ScheduleError("cannot read schedule: %s" % e)
    except yaml.YAMLError as e:
        raise ScheduleError("invalid YAML: %s" % e)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ScheduleError("schedule must be a mapping")
    tz_name = data.get("timezone") or "UTC"
    if not isinstance(tz_name, str):
        raise ScheduleError("timezone must be a string")
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ScheduleError("unknown timezone: %r" % tz_name)
    jobs = data.get("jobs") or []
    if not isinstance(jobs, list):
        raise ScheduleError("jobs must be a list")
    parsed = []
    for idx, j in enumerate(jobs):
        if not isinstance(j, dict):
            raise ScheduleError("job #%d must be a mapping" % idx)
        parsed.append(parse_job(j, tz, idx))
    return tz_name, tz, parsed


def parse_job(j, tz, idx):
    job_id = j.get("id")
    if job_id is None:
        raise ScheduleError("job #%d missing id" % idx)
    job_id = str(job_id)
    enabled = j.get("enabled", True)
    if enabled is None:
        enabled = True
    when = j.get("when") or {}
    if not isinstance(when, dict):
        raise ScheduleError("job %s: 'when' must be a mapping" % job_id)
    kind = str(when.get("kind", "")).strip().lower()
    if kind not in ("daily", "weekly", "once"):
        raise ScheduleError("job %s: invalid kind %r" % (job_id, when.get("kind")))
    job = {
        "id": job_id,
        "enabled": bool(enabled),
        "kind": kind,
        "source": j.get("source", MOUNT_PREFIX),
        "exclude": [str(p) for p in (j.get("exclude") or [])],
    }
    at = when.get("at")
    if at is None:
        raise ScheduleError("job %s: missing 'at'" % job_id)
    if kind == "once":
        job["once_at"] = parse_once(at, tz, job_id)
    else:
        job["hm"] = parse_hhmm(at, job_id)
        if kind == "weekly":
            days = when.get("days") or []
            if isinstance(days, str):
                days = [days]
            wd = set()
            for d in days:
                key = str(d).strip().lower()[:3]
                if key not in DAY_NAMES:
                    raise ScheduleError("job %s: invalid day %r" % (job_id, d))
                wd.add(DAY_NAMES.index(key))
            job["weekdays"] = wd
    return job


# --------------------------------------------------------------------------- #
# Scheduling
# --------------------------------------------------------------------------- #
def trigger_times(job, start, end, tz):
    """Return local trigger datetimes within [start, end] (both aware)."""
    if not job["enabled"]:
        return []
    if job["kind"] == "once":
        t = job["once_at"]
        return [t] if start <= t <= end else []
    h, m = job["hm"]
    d = start.astimezone(tz).date() - dt.timedelta(days=1)
    last = end.astimezone(tz).date() + dt.timedelta(days=1)
    out = []
    while d <= last:
        if job["kind"] == "daily" or d.weekday() in job["weekdays"]:
            t = local_at(d, h, m, tz)
            if t is not None and start <= t <= end:
                out.append(t)
        d += dt.timedelta(days=1)
    return out


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #
def resolve_source(source, mount):
    s = str(source) if source is not None else MOUNT_PREFIX
    if s.startswith(MOUNT_PREFIX):
        rel = s[len(MOUNT_PREFIX):]
    else:
        rel = s
    rel = rel.strip("/")
    return os.path.join(mount, rel) if rel else mount


def list_files(root):
    files = []
    if not os.path.isdir(root):
        return files
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            files.append(rel)
        # include symlinks to directories? treat them as non-traversed entries
    files.sort()
    return files


def run_job(job, mount):
    emit({"event": "JOB_STARTED", "job_id": job["id"], "exclude_count": len(job["exclude"])})
    selected = excluded = 0
    for rel in list_files(resolve_source(job["source"], mount)):
        pat = first_match(rel, job["exclude"])
        if pat is not None:
            excluded += 1
            emit({"event": "FILE_EXCLUDED", "job_id": job["id"], "path": rel, "pattern": pat})
        else:
            selected += 1
            emit({"event": "FILE_SELECTED", "job_id": job["id"], "path": rel})
    emit({"event": "JOB_COMPLETED", "job_id": job["id"], "selected": selected, "excluded": excluded})


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backup scheduler (simulation)")
    ap.add_argument("--schedule", required=True)
    ap.add_argument("--now", required=True)
    ap.add_argument("--duration", type=float, default=24.0)
    ap.add_argument("--mount", default=".")
    args = ap.parse_args(argv)

    try:
        if args.duration < 0:
            raise ScheduleError("--duration must be non-negative")
        now = floor_minute(parse_now(args.now))
        tz_name, tz, jobs = load_schedule(args.schedule)
    except ScheduleError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1

    start = now
    end = floor_minute(now + dt.timedelta(hours=args.duration))

    emit({"event": "SCHEDULE_PARSED", "timezone": tz_name, "jobs_total": len(jobs)})

    runs = []
    for job in jobs:
        for t in trigger_times(job, start, end, tz):
            runs.append((t.astimezone(dt.timezone.utc), job["id"], t, job))
    runs.sort(key=lambda r: (r[0], r[1]))

    for _, job_id, t, job in runs:
        emit({
            "event": "JOB_ELIGIBLE",
            "job_id": job_id,
            "kind": job["kind"],
            "now_local": format_local(t.astimezone(tz)),
        })
        run_job(job, args.mount)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
