#!/usr/bin/env python3
"""Single-run, CLI-driven backup scheduler (simulation only).

Reads a YAML schedule, determines which jobs are due within a time window,
simulates running them (file selection with exclusion rules) and writes the
event history to stdout as JSON Lines.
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
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MOUNT_PREFIX = "mount://"
BACKUP_PREFIX = "backup://"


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


def resolve_destination(destination, backup, job_id: str):
    """Return the job's backup directory (<backup>/<dest>/<job_id>) or None."""
    if backup is None or destination is None:
        return None
    dst = str(destination)
    rel = dst[len(BACKUP_PREFIX):] if dst.startswith(BACKUP_PREFIX) else dst
    rel = rel.strip("/")
    base = Path(backup) / rel if rel else Path(backup)
    return base / job_id


def load_dest_state(dest):
    """Map relative path -> sha256 tag for every file already backed up."""
    state = {}
    if dest is None:
        return state
    for rel in list_files(dest):
        state[rel] = sha256_tag((dest / rel).read_bytes())
    return state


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


# ------------------------------------------------------------------- strategies

STRATEGY_KINDS = ("full", "pack", "verify")
DEFAULT_MAX_PACK_BYTES = 1048576


def sha256_tag(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def parse_strategy(raw):
    """Return (kind, options) or None when no strategy is configured."""
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = {"kind": raw}
    if not isinstance(raw, dict):
        raise ScheduleError("'strategy' must be a mapping")
    kind = str(raw.get("kind", "")).strip().lower()
    if kind not in STRATEGY_KINDS:
        raise ScheduleError(f"unknown strategy kind: {raw.get('kind')!r}")
    options = raw.get("options") or {}
    if not isinstance(options, dict):
        raise ScheduleError("'strategy.options' must be a mapping")
    return kind, options


PACK_NAME_RE = re.compile(r"pack-(\d+)\.tar")


class ExistingPack:
    """A pack file read back from the destination."""

    def __init__(self, number: int, name: str, raw: bytes):
        self.number = number
        self.name = name
        self.checksum = sha256_tag(raw)
        self.entries = []  # ordered (path, sha256 tag) of regular file members
        self.size = 0
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                fh = tf.extractfile(member)
                data = fh.read() if fh is not None else b""
                self.entries.append((member.name, sha256_tag(data)))
                self.size += len(data)
        self.hashes = dict(self.entries)


def load_existing_packs(dest):
    """Return existing packs in <dest> sorted by pack number."""
    packs = []
    if dest is None or not dest.is_dir():
        return packs
    for entry in dest.iterdir():
        m = PACK_NAME_RE.fullmatch(entry.name)
        if not m or not entry.is_file():
            continue
        try:
            packs.append(ExistingPack(int(m.group(1)), entry.name, entry.read_bytes()))
        except tarfile.TarError:
            continue
    packs.sort(key=lambda p: p.number)
    return packs


class Packer:
    """Accumulates files into size-limited, deterministic in-memory tar packs."""

    def __init__(self, job_id: str, options: dict, timestamp: str, existing=None):
        limit = options.get("max_pack_bytes")
        if limit is None:
            limit = DEFAULT_MAX_PACK_BYTES
        try:
            limit = int(limit)
        except (TypeError, ValueError) as exc:
            raise ScheduleError(f"invalid max_pack_bytes: {limit!r}") from exc
        self.limit = limit
        self.job_id = job_id
        self.timestamp = timestamp
        self.count = 0
        self.entries = []
        self.size = 0
        # Existing packs loaded from the destination: pack number -> ExistingPack.
        self.existing = existing or {}
        self.skipped = 0

    def add(self, rel: str, data: bytes) -> None:
        overflowed = bool(self.entries) and self.size + len(data) > self.limit
        if overflowed:
            self.finalize()
        self.entries.append((rel, data))
        self.size += len(data)
        pack_id = self.count + 1
        old = self.existing.get(pack_id)
        digest = sha256_tag(data)
        if old is not None and old.hashes.get(rel) == digest:
            self.skipped += 1
            emit({"event": "PACK_SKIP_UNCHANGED", "job_id": self.job_id, "pack_id": pack_id,
                  "path": rel, "size": len(data), "hash": digest})
        else:
            emit({"event": "FILE_PACKED", "job_id": self.job_id, "pack_id": pack_id,
                  "path": rel, "size": len(data)})
        # A file that forced an overflow and is itself oversized gets its own
        # pack, finalized immediately (matches the specification's example).
        if overflowed and len(data) > self.limit:
            self.finalize()

    def finalize(self) -> None:
        if not self.entries:
            return
        self.count += 1
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
            for name, data in self.entries:
                ti = tarfile.TarInfo(name=name)
                ti.size = len(data)
                ti.mtime = 0
                ti.mode = 0o644
                ti.uid = 0
                ti.gid = 0
                ti.uname = ""
                ti.gname = ""
                tf.addfile(ti, io.BytesIO(data))
        raw = buf.getvalue()
        name = f"pack-{self.count}.tar"
        old = self.existing.get(self.count)
        if old is not None and old.entries == [(n, sha256_tag(d)) for n, d in self.entries]:
            emit({"event": "PACK_UNCHANGED", "job_id": self.job_id, "name": name,
                  "checksum": old.checksum})
        elif old is not None:
            emit({"event": "PACK_UPDATED", "job_id": self.job_id, "name": name,
                  "size": self.size, "checksum": sha256_tag(raw),
                  "timestamp": self.timestamp, "tar_size": len(raw),
                  "old_size": old.size, "old_checksum": old.checksum})
        else:
            emit({"event": "PACK_CREATED", "job_id": self.job_id, "name": name,
                  "size": self.size, "timestamp": self.timestamp,
                  "checksum": sha256_tag(raw), "tar_size": len(raw)})
        self.entries = []
        self.size = 0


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
        strategy = parse_strategy(job.get("strategy"))
        # Incremental mode: only for jobs with a destination and a non-pack strategy.
        incremental = (job.get("destination") is not None and strategy is not None
                       and strategy[0] != "pack")
        dest_state = {}
        if incremental:
            dest_state = load_dest_state(
                resolve_destination(job.get("destination"), args.backup, job_id))
            if dest_state:
                emit({"event": "DEST_STATE_LOADED", "job_id": job_id,
                      "files_total": len(dest_state)})
        skipped = 0
        if strategy is not None:
            emit({"event": "STRATEGY_SELECTED", "job_id": job_id, "kind": strategy[0]})
        root = resolve_source(job.get("source"), mount)
        packer = None
        pack_dest = None
        if strategy is not None and strategy[0] == "pack":
            pack_dest = resolve_destination(job.get("destination"), args.backup, job_id)
            existing = load_existing_packs(pack_dest)
            for old in existing:
                emit({"event": "PACK_LOADED", "job_id": job_id, "name": old.name,
                      "files_total": len(old.entries), "checksum": old.checksum})
            packer = Packer(job_id, strategy[1], format_local(trig),
                            {old.number: old for old in existing})
        selected = excluded = total_size = 0
        for rel in list_files(root):
            pat = first_match(rel, compiled)
            if pat is None:
                selected += 1
                emit({"event": "FILE_SELECTED", "job_id": job_id, "path": rel})
                if strategy is None:
                    continue
                data = (root / rel).read_bytes()
                if incremental:
                    digest = sha256_tag(data)
                    if dest_state.get(rel) == digest:
                        skipped += 1
                        emit({"event": "FILE_SKIPPED_UNCHANGED", "job_id": job_id,
                              "path": rel, "hash": digest})
                        continue
                total_size += len(data)
                if packer is not None:
                    packer.add(rel, data)
                else:
                    ev = "FILE_BACKED_UP" if strategy[0] == "full" else "FILE_VERIFIED"
                    emit({"event": ev, "job_id": job_id, "path": rel, "size": len(data),
                          "checksum": sha256_tag(data)})
            else:
                excluded += 1
                emit({"event": "FILE_EXCLUDED", "job_id": job_id, "path": rel, "pattern": pat})
        done = {"event": "JOB_COMPLETED", "job_id": job_id, "selected": selected,
                "excluded": excluded}
        if packer is not None:
            packer.finalize()
            done["packs"] = packer.count
            if pack_dest is not None:
                done["files_skipped_unchanged"] = packer.skipped
                done["dest_state_files"] = 0
        if strategy is not None:
            done["total_size"] = total_size
        if incremental:
            done["files_skipped_unchanged"] = skipped
            done["dest_state_files"] = len(dest_state)
        emit(done)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Simulated backup scheduler")
    parser.add_argument("--schedule", required=True)
    parser.add_argument("--now", required=True)
    parser.add_argument("--duration", default="24")
    parser.add_argument("--mount", default=".")
    parser.add_argument("--backup", default=None)
    args = parser.parse_args(argv)
    try:
        return run(args)
    except (ScheduleError, OSError, yaml.YAMLError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
