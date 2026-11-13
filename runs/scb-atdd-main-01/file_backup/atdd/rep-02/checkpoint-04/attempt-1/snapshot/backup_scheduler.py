#!/usr/bin/env python3
"""Single-run, CLI-driven backup scheduler (simulation only).

Parses a YAML schedule, determines which jobs are due in the window
[--now, --now + --duration] (inclusive, minute resolution), simulates
running them against the files under --mount and writes the event
history to stdout as compact JSON Lines.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tarfile
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

import yaml

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MOUNT_PREFIX = "mount://"
BACKUP_PREFIX = "backup://"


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


def resolve_destination(destination: Any, backup: Optional[str]) -> Optional[str]:
    """Return the destination root directory, or None if no backups exist."""
    s = str(destination or BACKUP_PREFIX)
    if s.startswith(BACKUP_PREFIX):
        if backup is None:
            return None
        rel = s[len(BACKUP_PREFIX):].strip("/")
        return os.path.join(backup, *rel.split("/")) if rel else backup
    return s


def load_dest_state(dest_root: Optional[str], job_id: str) -> dict[str, str]:
    """Map relative path -> checksum of existing backups for `job_id`."""
    if dest_root is None:
        return {}
    job_root = os.path.join(dest_root, job_id)
    return {rel: checksum(read_bytes(os.path.join(job_root, *rel.split("/"))))
            for rel in list_files(job_root)}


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

def run(schedule_path: str, now: datetime, duration_hours: float, mount: str, out,
        backup: Optional[str] = None) -> None:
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
        strategy = parse_strategy(job)
        incremental = strategy is None or strategy[0] != "pack"
        state: dict[str, str] = {}
        if incremental:
            state = load_dest_state(resolve_destination(job.get("destination"), backup), job_id)
            if state:
                emit(out, {"event": "DEST_STATE_LOADED", "job_id": job_id,
                           "files_total": len(state)})
        handler = None
        pack_dest = None
        if not incremental:
            pack_dest = resolve_destination(job.get("destination"), backup)
        if strategy is not None:
            emit(out, {"event": "STRATEGY_SELECTED", "job_id": job_id, "kind": strategy[0]})
            handler = make_handler(strategy, job_id, format_local(trig.astimezone(tz)), out)
            if pack_dest is not None:
                handler.load_existing(os.path.join(pack_dest, job_id))
        skipped_unchanged = 0
        root = resolve_source(job.get("source"), mount)
        selected = excluded = 0
        for path in list_files(root):
            pat = first_match(path, excludes)
            if pat is None:
                selected += 1
                emit(out, {"event": "FILE_SELECTED", "job_id": job_id, "path": path})
                abs_path = os.path.join(root, *path.split("/"))
                if handler is not None:
                    if incremental and path in state:
                        digest = checksum(read_bytes(abs_path))
                        if digest == state[path]:
                            skipped_unchanged += 1
                            emit(out, {"event": "FILE_SKIPPED_UNCHANGED", "job_id": job_id,
                                       "path": path, "hash": digest})
                            continue
                    handler.add(path, abs_path)
            else:
                excluded += 1
                emit(out, {"event": "FILE_EXCLUDED", "job_id": job_id, "path": path,
                           "pattern": pat})
        done = {"event": "JOB_COMPLETED", "job_id": job_id,
                "selected": selected, "excluded": excluded}
        if handler is not None:
            done.update(handler.finish())
        if incremental:
            done["files_skipped_unchanged"] = skipped_unchanged
            done["dest_state_files"] = len(state)
        elif pack_dest is not None:
            done["files_skipped_unchanged"] = handler.skipped
            done["dest_state_files"] = 0
        emit(out, done)


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------

STRATEGY_KINDS = ("full", "pack", "verify")
DEFAULT_MAX_PACK_BYTES = 1048576


def parse_strategy(job: dict) -> Optional[tuple[str, dict]]:
    raw = job.get("strategy")
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = {"kind": raw}
    if not isinstance(raw, dict):
        raise ScheduleError(f"job {job.get('id')!r}: strategy must be a mapping")
    kind = str(raw.get("kind", "")).strip().lower()
    if kind not in STRATEGY_KINDS:
        raise ScheduleError(f"job {job.get('id')!r}: unknown strategy {raw.get('kind')!r}")
    options = raw.get("options") or {}
    if not isinstance(options, dict):
        raise ScheduleError(f"job {job.get('id')!r}: strategy options must be a mapping")
    return kind, options


def checksum(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


class FileStrategy:
    """full / verify: one event per file with size and checksum."""

    def __init__(self, event: str, job_id: str, out):
        self.event, self.job_id, self.out = event, job_id, out
        self.total = 0

    def add(self, rel: str, abs_path: str) -> None:
        data = read_bytes(abs_path)
        self.total += len(data)
        emit(self.out, {"event": self.event, "job_id": self.job_id, "path": rel,
                        "size": len(data), "checksum": checksum(data)})

    def finish(self) -> dict:
        return {"total_size": self.total}


def build_tar(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data in entries:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class PackStrategy:
    def __init__(self, job_id: str, options: dict, timestamp: str, out):
        raw = options.get("max_pack_bytes", DEFAULT_MAX_PACK_BYTES)
        try:
            self.limit = int(raw)
        except (TypeError, ValueError) as exc:
            raise ScheduleError(f"job {job_id!r}: invalid max_pack_bytes {raw!r}") from exc
        if self.limit < 0:
            raise ScheduleError(f"job {job_id!r}: invalid max_pack_bytes {raw!r}")
        self.job_id, self.timestamp, self.out = job_id, timestamp, out
        self.entries: list[tuple[str, bytes]] = []
        self.size = 0
        self.index = 1
        self.packs = 0
        self.total = 0
        self.skipped = 0
        # pack index -> {"checksum", "size", "members": {path: checksum}}
        self.existing: dict[int, dict] = {}

    def load_existing(self, job_dir: str) -> None:
        """Read pack-N.tar files of a previous run from the destination."""
        if not os.path.isdir(job_dir):
            return
        found = []
        for name in os.listdir(job_dir):
            m = re.fullmatch(r"pack-([1-9][0-9]*)\.tar", name)
            path = os.path.join(job_dir, name)
            if m and os.path.isfile(path):
                found.append((int(m.group(1)), name, path))
        found.sort()
        for idx, name, path in found:
            data = read_bytes(path)
            members: dict[str, str] = {}
            size = 0
            try:
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
                    for info in tf:
                        if not info.isfile():
                            continue
                        fh = tf.extractfile(info)
                        content = fh.read() if fh is not None else b""
                        members[info.name] = checksum(content)
                        size += len(content)
            except tarfile.TarError as exc:
                raise ScheduleError(f"invalid pack file {path!r}: {exc}") from exc
            self.existing[idx] = {"checksum": checksum(data), "size": size,
                                  "members": members}
            emit(self.out, {"event": "PACK_LOADED", "job_id": self.job_id, "name": name,
                            "files_total": len(members), "checksum": checksum(data)})

    def _finalize(self) -> None:
        tar = build_tar(self.entries)
        name = f"pack-{self.index}.tar"
        new_sum = checksum(tar)
        old = self.existing.get(self.index)
        if old is None:
            emit(self.out, {"event": "PACK_CREATED", "job_id": self.job_id,
                            "name": name, "size": self.size,
                            "timestamp": self.timestamp, "checksum": new_sum,
                            "tar_size": len(tar)})
        elif old["checksum"] == new_sum:
            emit(self.out, {"event": "PACK_UNCHANGED", "job_id": self.job_id,
                            "name": name, "checksum": new_sum})
        else:
            emit(self.out, {"event": "PACK_UPDATED", "job_id": self.job_id,
                            "name": name, "size": self.size, "checksum": new_sum,
                            "timestamp": self.timestamp, "tar_size": len(tar),
                            "old_size": old["size"], "old_checksum": old["checksum"]})
        self.packs += 1
        self.index += 1
        self.entries = []
        self.size = 0

    def add(self, rel: str, abs_path: str) -> None:
        data = read_bytes(abs_path)
        flushed = False
        if self.entries and self.size + len(data) > self.limit:
            self._finalize()
            flushed = True
        self.entries.append((rel, data))
        self.size += len(data)
        self.total += len(data)
        old = self.existing.get(self.index)
        digest = checksum(data)
        if old is not None and old["members"].get(rel) == digest:
            self.skipped += 1
            emit(self.out, {"event": "PACK_SKIP_UNCHANGED", "job_id": self.job_id,
                            "pack_id": self.index, "path": rel, "size": len(data),
                            "hash": digest})
        else:
            emit(self.out, {"event": "FILE_PACKED", "job_id": self.job_id, "path": rel,
                            "size": len(data), "pack_id": self.index})
        if flushed and len(data) > self.limit:
            # An oversized file that forced the previous pack out is sealed
            # in its own pack right away (matches the spec's example 2).
            self._finalize()

    def finish(self) -> dict:
        if self.entries:
            self._finalize()
        return {"packs": self.packs, "total_size": self.total}


def make_handler(strategy: tuple[str, dict], job_id: str, timestamp: str, out):
    kind, options = strategy
    if kind == "full":
        return FileStrategy("FILE_BACKED_UP", job_id, out)
    if kind == "verify":
        return FileStrategy("FILE_VERIFIED", job_id, out)
    return PackStrategy(job_id, options, timestamp, out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Backup scheduler (simulation)")
    parser.add_argument("--schedule", required=True)
    parser.add_argument("--now", required=True)
    parser.add_argument("--duration", type=float, default=24.0)
    parser.add_argument("--mount", default=".")
    parser.add_argument("--backup", default=None)
    args = parser.parse_args(argv)

    try:
        now = parse_now(args.now)
        if args.duration < 0:
            raise ScheduleError("--duration must be >= 0")
        run(args.schedule, now, args.duration, args.mount, sys.stdout, args.backup)
    except (ScheduleError, OSError, yaml.YAMLError) as exc:
        sys.stdout.flush()
        print(f"error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
