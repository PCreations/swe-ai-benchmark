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
from datetime import datetime, timedelta, timezone, date, time as dtime
from functools import lru_cache
from typing import Any, Dict, Iterator, List, Optional, Tuple

import yaml

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # type: ignore


class ScheduleError(Exception):
    pass


DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
VALID_KINDS = ("daily", "weekly", "once")
VALID_STRATEGIES = ("full", "pack", "verify")
DEFAULT_MAX_PACK_BYTES = 1048576


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def emit(event: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------

def parse_now(value: str) -> datetime:
    s = value.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise ScheduleError(f"invalid --now timestamp: {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return floor_minute(dt.astimezone(timezone.utc))


def floor_minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def format_local(dt_utc: datetime, tz: ZoneInfo) -> str:
    local = dt_utc.astimezone(tz)
    s = local.strftime("%Y-%m-%dT%H:%M:%S")
    off = local.utcoffset() or timedelta(0)
    if off == timedelta(0):
        return s + "Z"
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"{s}{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}"


def local_to_utc(d: date, t: dtime, tz: ZoneInfo) -> datetime:
    naive = datetime.combine(d, t)
    aware = naive.replace(tzinfo=tz, fold=0)
    return floor_minute(aware.astimezone(timezone.utc))


def parse_hhmm(value: Any, job_id: str) -> dtime:
    if not isinstance(value, str):
        raise ScheduleError(f"job {job_id!r}: 'at' must be a string HH:MM")
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value)
    if not m:
        raise ScheduleError(f"job {job_id!r}: invalid 'at' time {value!r}")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ScheduleError(f"job {job_id!r}: invalid 'at' time {value!r}")
    return dtime(h, mi)


def parse_once_at(value: Any, tz: ZoneInfo, job_id: str) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            raise ScheduleError(f"job {job_id!r}: invalid 'at' timestamp {value!r}")
    else:
        raise ScheduleError(f"job {job_id!r}: invalid 'at' timestamp {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz, fold=0)
    return floor_minute(dt.astimezone(timezone.utc))


# --------------------------------------------------------------------------
# Schedule parsing
# --------------------------------------------------------------------------

class Job:
    def __init__(self, raw: Dict[str, Any], tz: ZoneInfo):
        if not isinstance(raw, dict):
            raise ScheduleError("each job must be a mapping")
        job_id = raw.get("id")
        if job_id is None or (isinstance(job_id, str) and job_id == ""):
            raise ScheduleError("job is missing 'id'")
        self.id = str(job_id)
        enabled = raw.get("enabled", True)
        self.enabled = True if enabled is None else bool(enabled)

        when = raw.get("when")
        if not isinstance(when, dict):
            raise ScheduleError(f"job {self.id!r}: missing or invalid 'when'")
        kind = when.get("kind")
        if not isinstance(kind, str) or kind.lower() not in VALID_KINDS:
            raise ScheduleError(f"job {self.id!r}: invalid kind {kind!r}")
        self.kind = kind.lower()

        self.at_time: Optional[dtime] = None
        self.once_at: Optional[datetime] = None
        self.days: List[int] = []
        if self.kind == "once":
            self.once_at = parse_once_at(when.get("at"), tz, self.id)
        else:
            self.at_time = parse_hhmm(when.get("at"), self.id)
        if self.kind == "weekly":
            days = when.get("days")
            if isinstance(days, str):
                days = [days]
            if not isinstance(days, list) or not days:
                raise ScheduleError(f"job {self.id!r}: weekly job requires 'days'")
            for d in days:
                key = str(d).strip().lower()
                if key not in DAY_NAMES:
                    raise ScheduleError(f"job {self.id!r}: invalid day {d!r}")
                idx = DAY_NAMES.index(key)
                if idx not in self.days:
                    self.days.append(idx)

        source = raw.get("source", "mount://")
        if not isinstance(source, str):
            raise ScheduleError(f"job {self.id!r}: invalid 'source'")
        if not source.startswith("mount://"):
            raise ScheduleError(f"job {self.id!r}: source must start with 'mount://'")
        raw_rel = source[len("mount://"):]
        self.source_abs = raw_rel.startswith("/")
        self.source_raw = raw_rel
        parts = [seg for seg in raw_rel.split("/") if seg not in ("", ".")]
        self.source_rel = "/".join(parts)

        if "destination" not in raw or raw.get("destination") is None:
            raise ScheduleError(f"job {self.id!r}: missing required 'destination'")
        dest = raw.get("destination")
        if not isinstance(dest, str):
            raise ScheduleError(f"job {self.id!r}: invalid 'destination'")
        dest = dest.strip()
        if "://" in dest:
            dest_rel = dest.split("://", 1)[1]
        else:
            dest_rel = dest
        self.dest_abs = dest_rel.startswith("/")
        self.dest_rel = "/".join(seg for seg in dest_rel.split("/") if seg not in ("", "."))

        exclude = raw.get("exclude") or []
        if isinstance(exclude, str):
            exclude = [exclude]
        if not isinstance(exclude, list):
            raise ScheduleError(f"job {self.id!r}: 'exclude' must be a list")
        self.exclude: List[str] = [str(p) for p in exclude]

        self.strategy: Optional[str] = None
        self.max_pack_bytes = DEFAULT_MAX_PACK_BYTES
        strategy = raw.get("strategy")
        if strategy is not None:
            if isinstance(strategy, str):
                strategy = {"kind": strategy}
            if not isinstance(strategy, dict):
                raise ScheduleError(f"job {self.id!r}: invalid 'strategy'")
            skind = strategy.get("kind")
            if not isinstance(skind, str) or skind.strip().lower() not in VALID_STRATEGIES:
                raise ScheduleError(f"job {self.id!r}: invalid strategy kind {skind!r}")
            self.strategy = skind.strip().lower()
            options = strategy.get("options") or {}
            if not isinstance(options, dict):
                raise ScheduleError(f"job {self.id!r}: strategy 'options' must be a mapping")
            if self.strategy == "pack" and options.get("max_pack_bytes") is not None:
                mpb = options.get("max_pack_bytes")
                try:
                    if isinstance(mpb, bool):
                        raise ValueError
                    if isinstance(mpb, float) and mpb != int(mpb):
                        raise ValueError
                    mpb = int(mpb)
                except (TypeError, ValueError):
                    raise ScheduleError(f"job {self.id!r}: invalid max_pack_bytes {mpb!r}")
                if mpb <= 0:
                    raise ScheduleError(f"job {self.id!r}: max_pack_bytes must be positive")
                self.max_pack_bytes = mpb

        tags = raw.get("tags") or []
        self.tags = [str(t) for t in tags] if isinstance(tags, list) else []

    def triggers(self, start: datetime, end: datetime, tz: ZoneInfo) -> List[datetime]:
        """Return trigger instants (UTC) within [start, end] inclusive."""
        out: List[datetime] = []
        if self.kind == "once":
            assert self.once_at is not None
            if start <= self.once_at <= end:
                out.append(self.once_at)
            return out
        assert self.at_time is not None
        d = start.astimezone(tz).date() - timedelta(days=1)
        last = end.astimezone(tz).date() + timedelta(days=1)
        while d <= last:
            if self.kind == "daily" or d.weekday() in self.days:
                t = local_to_utc(d, self.at_time, tz)
                if start <= t <= end and t not in out:
                    out.append(t)
            d += timedelta(days=1)
        return out


def load_schedule(path: str) -> Tuple[str, ZoneInfo, List[Job]]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except OSError as e:
        raise ScheduleError(f"cannot read schedule: {e}")
    except yaml.YAMLError as e:
        raise ScheduleError(f"invalid YAML: {e}")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ScheduleError("schedule must be a mapping")
    tz_name = data.get("timezone") or "UTC"
    tz_name = str(tz_name)
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ScheduleError(f"unknown timezone {tz_name!r}")
    raw_jobs = data.get("jobs") or []
    if not isinstance(raw_jobs, list):
        raise ScheduleError("'jobs' must be a list")
    jobs = [Job(j, tz) for j in raw_jobs]
    return tz_name, tz, jobs


# --------------------------------------------------------------------------
# Glob matching
# --------------------------------------------------------------------------

@lru_cache(maxsize=None)
def compile_glob(pattern: str) -> "re.Pattern[str]":
    i, n = 0, len(pattern)
    out: List[str] = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                j = i
                while j < n and pattern[j] == "*":
                    j += 1
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    # "**/" -> zero or more directories
                    out.append("(?:.*/)?")
                    i = j + 1
                elif at_seg_start and j == n and i > 0:
                    # trailing "/**" -> anything below
                    out.append(".*")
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
                body = body.replace("\\", "\\\\").replace("^", "\\^")
                if neg:
                    out.append("[^/" + body + "]")
                else:
                    out.append("[" + body + "]")
                i = j + 1
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            i += 2
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z", re.DOTALL)


def glob_match(pattern: str, path: str) -> bool:
    pat = pattern
    while pat.startswith("./"):
        pat = pat[2:]
    if pat.startswith("/"):
        pat = pat.lstrip("/")
    try:
        return compile_glob(pat).match(path) is not None
    except re.error:
        return False


def first_matching(patterns: List[str], path: str) -> Optional[str]:
    for p in patterns:
        if glob_match(p, path):
            return p
    return None


# --------------------------------------------------------------------------
# File walking
# --------------------------------------------------------------------------

def list_files(root: str) -> List[str]:
    files: List[str] = []
    if os.path.isfile(root):
        return [os.path.basename(root)]
    if not os.path.isdir(root):
        return files
    seen = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        real = os.path.realpath(dirpath)
        if real in seen:
            dirnames[:] = []
            continue
        seen.add(real)
        rel_dir = os.path.relpath(dirpath, root)
        for name in filenames:
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            files.append(rel.replace(os.sep, "/"))
    files.sort()
    return files


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def resolve_root(job: Job, mount: Optional[str], schedule_path: str) -> str:
    """Resolve the on-disk directory for a job's source, with fallbacks."""
    rel = job.source_rel
    sched_dir = os.path.dirname(os.path.abspath(schedule_path))
    bases: List[str] = []
    if mount is not None:
        mount = os.path.expanduser(mount)
        bases.append(mount)
        if not os.path.isabs(mount):
            bases.append(os.path.join(sched_dir, mount))
    else:
        bases.append(os.getcwd())
        bases.append(sched_dir)
    candidates = [os.path.join(b, rel) if rel else b for b in bases]
    if job.source_abs and rel:
        candidates.append("/" + rel)
    for c in candidates:
        if os.path.isdir(c):
            return c
    for c in candidates:
        if os.path.exists(c):
            return c
    return candidates[0]


def resolve_dest(job: Job, backup: Optional[str]) -> Optional[str]:
    """Return the on-disk directory holding this job's backups, or None."""
    if backup is None:
        return None
    base = os.path.expanduser(backup)
    if job.dest_abs and job.dest_rel and not os.path.isdir(os.path.join(base, job.dest_rel)) \
            and os.path.isdir("/" + job.dest_rel):
        dest = "/" + job.dest_rel
    else:
        dest = os.path.join(base, job.dest_rel) if job.dest_rel else base
    return os.path.join(dest, job.id)


def load_dest_state(job_dir: Optional[str]) -> Dict[str, str]:
    """Map relative path -> sha256 tag for existing backed-up files."""
    state: Dict[str, str] = {}
    if job_dir is None or not os.path.isdir(job_dir):
        return state
    for rel in list_files(job_dir):
        if rel.lower().endswith(".tar"):
            continue
        state[rel] = sha256_tag(read_file(os.path.join(job_dir, rel)))
    return state


def read_file(path: str) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def sha256_tag(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def build_tar(entries: List[Tuple[str, bytes]]) -> bytes:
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
            info.type = tarfile.REGTYPE
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class OldPack:
    def __init__(self, index: int, name: str, checksum: str,
                 files: List[Tuple[str, str, int]]):
        self.index = index
        self.name = name
        self.checksum = checksum
        self.files = files  # (path, hash, size) in archive order
        self.lookup = {p: h for p, h, _ in files}
        self.size = sum(sz for _, _, sz in files)


def load_packs(job_dir: Optional[str]) -> Dict[int, OldPack]:
    packs: Dict[int, OldPack] = {}
    if job_dir is None or not os.path.isdir(job_dir):
        return packs
    try:
        names = os.listdir(job_dir)
    except OSError:
        return packs
    for name in names:
        m = re.fullmatch(r"pack-(\d+)\.tar", name)
        if not m or not os.path.isfile(os.path.join(job_dir, name)):
            continue
        idx = int(m.group(1))
        raw = read_file(os.path.join(job_dir, name))
        files: List[Tuple[str, str, int]] = []
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    fh = tf.extractfile(member)
                    data = fh.read() if fh is not None else b""
                    path = member.name
                    while path.startswith("./"):
                        path = path[2:]
                    files.append((path, sha256_tag(data), len(data)))
        except (tarfile.TarError, OSError, EOFError):
            files = []
        if idx not in packs:
            packs[idx] = OldPack(idx, name, sha256_tag(raw), files)
    return dict(sorted(packs.items()))


class Packer:
    def __init__(self, job: Job, timestamp: str,
                 old_packs: Optional[Dict[int, OldPack]] = None):
        self.job = job
        self.timestamp = timestamp
        self.limit = job.max_pack_bytes
        self.index = 1
        self.entries: List[Tuple[str, bytes]] = []
        self.size = 0
        self.created = 0
        self.old_packs = old_packs or {}
        self.all_skipped = True
        self.skipped = 0

    def finalize(self) -> None:
        if not self.entries:
            return
        name = f"pack-{self.index}.tar"
        old = self.old_packs.get(self.index)
        if old is not None and self.all_skipped:
            emit({"event": "PACK_UNCHANGED", "job_id": self.job.id,
                  "name": name, "checksum": old.checksum})
        else:
            tar = build_tar(self.entries)
            ev: Dict[str, Any] = {
                "event": "PACK_CREATED" if old is None else "PACK_UPDATED",
                "job_id": self.job.id, "name": name, "size": self.size,
                "checksum": sha256_tag(tar), "timestamp": self.timestamp,
                "tar_size": len(tar)}
            if old is not None:
                ev["old_size"] = old.size
                ev["old_checksum"] = old.checksum
            emit(ev)
        self.created += 1
        self.index += 1
        self.entries = []
        self.size = 0
        self.all_skipped = True

    def add(self, rel: str, data: bytes) -> None:
        if self.entries and self.size + len(data) > self.limit:
            self.finalize()
        self.entries.append((rel, data))
        self.size += len(data)
        old = self.old_packs.get(self.index)
        digest = sha256_tag(data) if old is not None else None
        if old is not None and old.lookup.get(rel) == digest:
            self.skipped += 1
            emit({"event": "PACK_SKIP_UNCHANGED", "job_id": self.job.id,
                  "pack_id": self.index, "path": rel, "size": len(data),
                  "hash": digest})
        else:
            self.all_skipped = False
            emit({"event": "FILE_PACKED", "job_id": self.job.id, "pack_id": self.index,
                  "path": rel, "size": len(data)})


def run_job(job: Job, mount: Optional[str], trigger: datetime, tz: ZoneInfo,
            schedule_path: str = ".", backup: Optional[str] = None) -> None:
    now_local = format_local(trigger, tz)
    emit({"event": "JOB_ELIGIBLE", "job_id": job.id, "kind": job.kind,
          "now_local": now_local})
    emit({"event": "JOB_STARTED", "job_id": job.id, "exclude_count": len(job.exclude)})
    job_dir = resolve_dest(job, backup)
    dest_state = load_dest_state(job_dir)
    if dest_state:
        emit({"event": "DEST_STATE_LOADED", "job_id": job.id,
              "files_total": len(dest_state)})
    incremental = job.strategy in ("full", "verify")
    skipped = 0
    if job.strategy is not None:
        emit({"event": "STRATEGY_SELECTED", "job_id": job.id, "kind": job.strategy})
    root = resolve_root(job, mount, schedule_path)
    packer = None
    old_packs: Dict[int, OldPack] = {}
    if job.strategy == "pack":
        old_packs = load_packs(job_dir)
        for op in old_packs.values():
            emit({"event": "PACK_LOADED", "job_id": job.id, "name": op.name,
                  "files_total": len(op.files), "checksum": op.checksum})
        packer = Packer(job, now_local, old_packs)
    selected = excluded = 0
    total_size = 0
    pack_with_dest = packer is not None and backup is not None
    candidates = list_files(root)
    if pack_with_dest:
        # Pack strategy with a destination: filter exclusions first, then pack.
        kept: List[str] = []
        for rel in candidates:
            pat = first_matching(job.exclude, rel)
            if pat is not None:
                excluded += 1
                emit({"event": "FILE_EXCLUDED", "job_id": job.id, "path": rel,
                      "pattern": pat})
            else:
                kept.append(rel)
        candidates = kept
    for rel in candidates:
        pat = None if pack_with_dest else first_matching(job.exclude, rel)
        if pat is not None:
            excluded += 1
            emit({"event": "FILE_EXCLUDED", "job_id": job.id, "path": rel, "pattern": pat})
            continue
        selected += 1
        emit({"event": "FILE_SELECTED", "job_id": job.id, "path": rel})
        if job.strategy is None:
            continue
        full_path = root if os.path.isfile(root) else os.path.join(root, rel)
        data = read_file(full_path)
        if incremental:
            digest = sha256_tag(data)
            if dest_state.get(rel) == digest:
                skipped += 1
                emit({"event": "FILE_SKIPPED_UNCHANGED", "job_id": job.id,
                      "path": rel, "hash": digest})
                continue
        total_size += len(data)
        if packer is not None:
            packer.add(rel, data)
        else:
            ev = "FILE_BACKED_UP" if job.strategy == "full" else "FILE_VERIFIED"
            emit({"event": ev, "job_id": job.id, "path": rel, "size": len(data),
                  "checksum": sha256_tag(data)})
    completed: Dict[str, Any] = {"event": "JOB_COMPLETED", "job_id": job.id,
                                 "selected": selected, "excluded": excluded}
    if packer is not None:
        packer.finalize()
        completed["packs"] = packer.created
        if old_packs or backup is not None:
            completed["files_skipped_unchanged"] = packer.skipped
            completed["dest_state_files"] = len(dest_state)
    if job.strategy in ("full", "pack"):
        completed["total_size"] = total_size
    if incremental:
        completed["files_skipped_unchanged"] = skipped
        completed["dest_state_files"] = len(dest_state)
    emit(completed)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Simulated backup scheduler")
    parser.add_argument("--schedule", required=True)
    parser.add_argument("--now", required=True)
    parser.add_argument("--duration", default="24")
    parser.add_argument("--mount", default=None)
    parser.add_argument("--backup", default=None)
    args = parser.parse_args(argv)

    try:
        now = parse_now(args.now)
        try:
            duration = float(args.duration)
        except ValueError:
            raise ScheduleError(f"invalid --duration {args.duration!r}")
        if duration < 0 or duration != duration:
            raise ScheduleError("--duration must be non-negative")
        end = floor_minute(now + timedelta(hours=duration))
        tz_name, tz, jobs = load_schedule(args.schedule)
    except ScheduleError as e:
        sys.stderr.write(f"error: {e}\n")
        return 1

    emit({"event": "SCHEDULE_PARSED", "timezone": tz_name, "jobs_total": len(jobs)})

    occurrences: List[Tuple[datetime, str, int, Job]] = []
    for idx, job in enumerate(jobs):
        if not job.enabled:
            continue
        for t in job.triggers(now, end, tz):
            occurrences.append((t, job.id, idx, job))
    occurrences.sort(key=lambda o: (o[0], o[1], o[2]))

    for t, _, _, job in occurrences:
        run_job(job, args.mount, t, tz, args.schedule, args.backup)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
