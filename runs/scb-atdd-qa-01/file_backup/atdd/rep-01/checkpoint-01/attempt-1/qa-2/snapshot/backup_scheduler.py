#!/usr/bin/env python3
"""Single-run backup scheduler (simulation only).

Parses a YAML schedule, determines which jobs are due in the window
[--now, --now + --duration] (inclusive, minute resolution), simulates running
them by walking the source tree and applying exclusion globs, and writes the
event history as compact JSON Lines to stdout.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from zoneinfo import ZoneInfo

try:  # PyYAML is the declared dependency; a minimal fallback keeps us usable.
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class ScheduleError(Exception):
    pass


# ---------------------------------------------------------------------------
# YAML loading
# ---------------------------------------------------------------------------

def _strip_comment(line: str) -> str:
    out, quote = [], None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _split_flow(text: str):
    items, cur, quote, depth = [], [], None, 0
    for ch in text:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        items.append("".join(cur))
    return [i.strip() for i in items]


def _scalar(text: str):
    t = text.strip()
    if t.startswith("[") and t.endswith("]"):
        return [_scalar(i) for i in _split_flow(t[1:-1])]
    if len(t) >= 2 and t[0] == t[-1] == '"':
        return json.loads(t)
    if len(t) >= 2 and t[0] == t[-1] == "'":
        return t[1:-1].replace("''", "'")
    low = t.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~", ""):
        return None
    if re.fullmatch(r"[-+]?\d+", t):
        return int(t)
    return t


def _mini_yaml(text: str):
    lines = []
    for raw in text.splitlines():
        s = _strip_comment(raw)
        if s.strip() and s.strip() not in ("---",):
            lines.append((len(s) - len(s.lstrip(" ")), s.strip()))
    pos = 0

    def parse_block(indent):
        nonlocal pos
        if pos >= len(lines):
            return None
        if lines[pos][1].startswith("- ") or lines[pos][1] == "-":
            return parse_list(lines[pos][0])
        return parse_map(lines[pos][0])

    def parse_list(indent):
        nonlocal pos
        result = []
        while pos < len(lines) and lines[pos][0] == indent and (
                lines[pos][1].startswith("- ") or lines[pos][1] == "-"):
            content = lines[pos][1][1:].strip()
            if not content:
                pos += 1
                result.append(parse_block(indent + 1))
                continue
            if re.match(r"^[^\"'\[{][^:]*:(\s|$)", content):
                # inline mapping start: re-write line as mapping at deeper indent
                lines[pos] = (indent + 2, content)
                result.append(parse_map(indent + 2))
            else:
                pos += 1
                result.append(_scalar(content))
        return result

    def parse_map(indent):
        nonlocal pos
        result = {}
        while pos < len(lines) and lines[pos][0] == indent and not lines[pos][1].startswith("- "):
            m = re.match(r"^([^:]+?)\s*:(?:\s+(.*))?$", lines[pos][1])
            if not m:
                raise ScheduleError(f"cannot parse line: {lines[pos][1]}")
            key, val = m.group(1).strip().strip("\"'"), m.group(2)
            pos += 1
            if val is None or val == "":
                if pos < len(lines) and (lines[pos][0] > indent or (
                        lines[pos][0] == indent and lines[pos][1].startswith("- "))):
                    result[key] = parse_block(lines[pos][0])
                else:
                    result[key] = None
            else:
                result[key] = _scalar(val)
        return result

    return parse_block(0)


def load_yaml(path: str):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if yaml is not None:
        return yaml.safe_load(text)
    return _mini_yaml(text)


# ---------------------------------------------------------------------------
# Time handling
# ---------------------------------------------------------------------------

def parse_now(value: str) -> dt.datetime:
    v = value.strip()
    if v.endswith(("Z", "z")):
        v = v[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(v)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.replace(second=0, microsecond=0)


def parse_hhmm(value) -> tuple[int, int]:
    if isinstance(value, int) and not isinstance(value, bool):
        # YAML 1.1 sexagesimal: unquoted 03:30 -> 210
        return divmod(value, 60)
    if isinstance(value, dt.time):
        return value.hour, value.minute
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*", str(value))
    if not m:
        raise ScheduleError(f"invalid time: {value!r}")
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        raise ScheduleError(f"invalid time: {value!r}")
    return h, mi


def parse_once(value, tz) -> dt.datetime:
    if isinstance(value, dt.datetime):
        local = value
    elif isinstance(value, dt.date):
        local = dt.datetime(value.year, value.month, value.day)
    else:
        s = str(value).strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        local = dt.datetime.fromisoformat(s)
    if local.tzinfo is None:
        local = local.replace(tzinfo=tz)
    else:
        local = local.astimezone(tz)
    return local.replace(second=0, microsecond=0)


def format_local(t: dt.datetime) -> str:
    s = t.isoformat(timespec="seconds")
    if t.utcoffset() == dt.timedelta(0):
        s = s[: -len("+00:00")] + "Z"
    return s


def _local(date: dt.date, h: int, m: int, tz) -> dt.datetime:
    return dt.datetime(date.year, date.month, date.day, h, m, tzinfo=tz)


def triggers(job: dict, tz, start: dt.datetime, end: dt.datetime):
    """Return all local trigger times within [start, end], in chronological order."""
    when = job.get("when") or {}
    kind = str(when.get("kind", "")).lower()
    if kind == "once":
        t = parse_once(when.get("at"), tz)
        return [t] if start <= t <= end else []
    if kind not in ("daily", "weekly"):
        raise ScheduleError(f"unknown kind: {kind!r}")
    h, m = parse_hhmm(when.get("at"))
    days = None
    if kind == "weekly":
        raw = when.get("days") or []
        if isinstance(raw, str):
            raw = [raw]
        days = set()
        for d in raw:
            key = str(d).strip().lower()[:3]
            if key not in WEEKDAYS:
                raise ScheduleError(f"invalid day: {d!r}")
            days.add(WEEKDAYS.index(key))
    start_l, end_l = start.astimezone(tz), end.astimezone(tz)
    day = start_l.date() - dt.timedelta(days=1)
    last = end_l.date() + dt.timedelta(days=1)
    found = []
    while day <= last:
        if days is None or day.weekday() in days:
            t = _local(day, h, m, tz)
            if start <= t <= end and t not in found:
                found.append(t)
        day += dt.timedelta(days=1)
    return sorted(found)


# ---------------------------------------------------------------------------
# Globbing
# ---------------------------------------------------------------------------

def glob_to_regex(pattern: str) -> re.Pattern:
    i, n, out = 0, len(pattern), []
    while i < n:
        if pattern.startswith("**", i):
            j = i + 2
            at_seg_start = i == 0 or pattern[i - 1] == "/"
            if at_seg_start and pattern.startswith("/", j):
                out.append("(?:.*/)?")
                i = j + 1
            else:
                out.append(".*")
                i = j
            continue
        c = pattern[i]
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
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
            else:
                body = pattern[i + 1:j]
                neg = body[:1] in ("!", "^")
                if neg:
                    body = body[1:]
                body = body.replace("\\", "\\\\")
                out.append(("[^/" if neg else "[") + body + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out) + r"\Z")


def list_files(root: str) -> list[str]:
    """List every file under `root` (following directory symlinks, with a
    guard against symlink loops), as POSIX paths relative to `root`."""
    files = []

    def walk(abs_dir: str, rel_dir: str, ancestors: frozenset):
        try:
            entries = list(os.scandir(abs_dir))
        except OSError:
            return
        for entry in entries:
            rel = entry.name if not rel_dir else rel_dir + "/" + entry.name
            try:
                is_dir = entry.is_dir(follow_symlinks=True)
            except OSError:
                is_dir = False
            if is_dir:
                real = os.path.realpath(entry.path)
                if real in ancestors:
                    continue  # symlink loop
                walk(entry.path, rel, ancestors | {real})
            else:
                files.append(rel)

    walk(root, "", frozenset({os.path.realpath(root)}))
    return sorted(files)


def resolve_source(source: str, mount: str) -> str:
    src = str(source or "mount://").strip()
    if "://" in src:
        # Paths after `://` are relative to the mount root.
        src = src.split("://", 1)[1]
    elif os.path.isabs(src) and os.path.isdir(src):
        return src
    rel = src.strip("/")
    if rel in ("", "."):
        return mount
    return os.path.join(mount, rel)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Backup scheduler (simulation)")
    ap.add_argument("--schedule", required=True)
    ap.add_argument("--now", required=True)
    ap.add_argument("--duration", type=float, default=24.0)
    ap.add_argument("--mount", default=".")
    args = ap.parse_args(argv)

    mount = args.mount
    if not os.path.isdir(mount) and not os.path.isabs(mount):
        alt = os.path.join(os.path.dirname(os.path.abspath(args.schedule)), mount)
        if os.path.isdir(alt):
            mount = alt
    args.mount = mount

    try:
        data = load_yaml(args.schedule) or {}
        if not isinstance(data, dict):
            raise ScheduleError("schedule must be a mapping")
        tz_name = data.get("timezone") or "UTC"
        tz = ZoneInfo(str(tz_name))
        jobs = data.get("jobs") or []
        now = parse_now(args.now)
        if args.duration < 0:
            raise ScheduleError("duration must be non-negative")
        end = now + dt.timedelta(hours=args.duration)
        end = end.replace(second=0, microsecond=0)

        due = []
        for job in jobs:
            if job.get("enabled", True) is False:
                continue
            for t in triggers(job, tz, now, end):
                due.append((str(job.get("id")), job, t))
    except (ScheduleError, ValueError, OSError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    emit({"event": "SCHEDULE_PARSED", "timezone": str(tz_name), "jobs_total": len(jobs)})
    for job_id, job, trig in sorted(due, key=lambda x: (x[0], x[2])):
        kind = str(job["when"].get("kind")).lower()
        emit({"event": "JOB_ELIGIBLE", "job_id": job_id, "kind": kind,
              "now_local": format_local(trig.astimezone(tz))})
        patterns = [str(p) for p in (job.get("exclude") or [])]
        compiled = [(p, glob_to_regex(p)) for p in patterns]
        emit({"event": "JOB_STARTED", "job_id": job_id, "exclude_count": len(patterns)})
        selected = excluded = 0
        root = resolve_source(job.get("source"), args.mount)
        for rel in list_files(root) if os.path.isdir(root) else []:
            hit = next((p for p, rx in compiled if rx.match(rel)), None)
            if hit is None:
                selected += 1
                emit({"event": "FILE_SELECTED", "job_id": job_id, "path": rel})
            else:
                excluded += 1
                emit({"event": "FILE_EXCLUDED", "job_id": job_id, "path": rel, "pattern": hit})
        emit({"event": "JOB_COMPLETED", "job_id": job_id,
              "selected": selected, "excluded": excluded})
    return 0


if __name__ == "__main__":
    sys.exit(main())
