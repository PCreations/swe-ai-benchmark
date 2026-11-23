#!/usr/bin/env python3
"""Single-run backup scheduler (simulation).

Reads a YAML schedule, determines which jobs are due within a time window,
simulates running them over a mounted source tree, and emits JSON Lines events
on stdout.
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
from zoneinfo import ZoneInfo

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


# --------------------------------------------------------------------------- YAML


def load_yaml(text: str):
    try:
        import yaml  # type: ignore
    except ImportError:  # pragma: no cover - fallback for minimal environments
        return _mini_yaml(text)
    return yaml.safe_load(text)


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


def _scalar(tok: str):
    tok = tok.strip()
    if tok == "":
        return None
    if tok[0] in "\"'" and tok[-1] == tok[0] and len(tok) >= 2:
        return tok[1:-1]
    if tok.startswith("[") or tok.startswith("{"):
        parts = _split_flow(tok[1:-1])
        if tok.startswith("["):
            return [_scalar(p) for p in parts]
        out = {}
        for p in parts:
            kv = _split_kv(p)
            if kv is None:
                raise ValueError(f"cannot parse flow mapping entry: {p!r}")
            out[kv[0]] = _scalar(kv[1])
        return out
    low = tok.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", tok):
        return int(tok)
    return tok


def _split_flow(inner: str):
    """Split a flow collection body on top-level commas."""
    if not inner.strip():
        return []
    items, cur, quote, depth = [], [], None, 0
    for ch in inner:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    items.append("".join(cur).strip())
    return [i for i in items if i]


def _split_kv(s: str):
    m = re.match(r"""^("[^"]*"|'[^']*'|[^:]+?):(\s+(.*)|$)""", s)
    if not m:
        return None
    return _scalar(m.group(1)), (m.group(3) or "")


def _mini_yaml(text: str):
    lines = []
    for raw in text.splitlines():
        line = _strip_comment(raw)
        if line.strip():
            lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    pos = 0

    def parse_block(indent):
        nonlocal pos
        if pos >= len(lines):
            return None
        if lines[pos][1].startswith("- ") or lines[pos][1] == "-":
            result = []
            while pos < len(lines) and lines[pos][0] == indent and (
                lines[pos][1].startswith("- ") or lines[pos][1] == "-"
            ):
                rest = lines[pos][1][1:].strip()
                if not rest:
                    pos += 1
                    result.append(parse_block(lines[pos][0]) if pos < len(lines) and lines[pos][0] > indent else None)
                elif _split_kv(rest) and not rest.startswith(("[", '"', "'")):
                    # mapping starting on the dash line
                    lines[pos] = (indent + 2, rest)
                    result.append(parse_block(indent + 2))
                else:
                    pos += 1
                    result.append(_scalar(rest))
            return result
        result = {}
        while pos < len(lines) and lines[pos][0] == indent:
            kv = _split_kv(lines[pos][1])
            if kv is None:
                raise ValueError(f"cannot parse line: {lines[pos][1]}")
            key, val = kv
            pos += 1
            if val.strip() == "":
                if pos < len(lines) and (lines[pos][0] > indent or (
                    lines[pos][0] == indent and lines[pos][1].startswith("-"))):
                    result[key] = parse_block(lines[pos][0])
                else:
                    result[key] = None
            else:
                result[key] = _scalar(val)
        return result

    return parse_block(lines[0][0]) if lines else None


# --------------------------------------------------------------------------- glob


def glob_to_regex(pattern: str) -> re.Pattern:
    i, n, out = 0, len(pattern), []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                j = i + 2
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                else:
                    out.append(".*")
                    i = j
                continue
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
                body = pattern[i + 1 : j]
                neg = body[:1] in ("!", "^")
                if neg:
                    body = body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[" + ("^" if neg else "") + body + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out), re.DOTALL)


# --------------------------------------------------------------------------- time


def fmt_local(dt: datetime) -> str:
    s = dt.isoformat(timespec="seconds")
    if s.endswith("+00:00"):
        s = s[:-6] + "Z"
    return s


def parse_now(value: str, tz: ZoneInfo) -> datetime:
    v = value.strip()
    if v.endswith(("Z", "z")):
        v = v[:-1] + "+00:00"
    dt = datetime.fromisoformat(v)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc).replace(second=0, microsecond=0)


def parse_hhmm(value) -> time:
    if isinstance(value, int):  # YAML 1.1 sexagesimal e.g. 03:30 unquoted
        return time(value // 60, value % 60)
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value))
    if not m:
        raise ValueError(f"invalid time: {value!r}")
    return time(int(m.group(1)), int(m.group(2)))


def local_to_utc(d: date, t: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(d, t).replace(tzinfo=tz).astimezone(timezone.utc)


def triggers(job: dict, tz: ZoneInfo, start: datetime, end: datetime):
    """Return sorted UTC trigger datetimes of job within [start, end]."""
    when = job.get("when") or {}
    kind = str(when.get("kind", "")).lower()
    at = when.get("at")
    found = []
    if kind == "once":
        if isinstance(at, datetime):
            dt = at
        elif isinstance(at, date):
            dt = datetime.combine(at, time())
        else:
            s = str(at).strip()
            if s.endswith(("Z", "z")):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        dt = dt.astimezone(timezone.utc).replace(second=0, microsecond=0)
        if start <= dt <= end:
            found.append(dt)
        return found
    t = parse_hhmm(at)
    days = None
    if kind == "weekly":
        days = {str(d).strip().lower()[:3] for d in (when.get("days") or [])}
    elif kind != "daily":
        raise ValueError(f"unknown kind: {kind!r}")
    d = start.astimezone(tz).date() - timedelta(days=1)
    last = end.astimezone(tz).date() + timedelta(days=1)
    while d <= last:
        if days is None or DAY_NAMES[d.weekday()] in days:
            dt = local_to_utc(d, t, tz)
            if start <= dt <= end:
                found.append(dt)
        d += timedelta(days=1)
    return sorted(set(found))


# --------------------------------------------------------------------------- files


def mount_candidates(mount, schedule_path: str):
    """Candidate mount roots, in priority order.

    An absolute --mount is used as-is.  A relative --mount (or the default,
    the current directory, when --mount is omitted) is resolved against the
    working directory first and then against the schedule file's directory.
    """
    sched_dir = os.path.dirname(os.path.abspath(schedule_path))
    if mount is None:
        return [os.getcwd(), sched_dir]
    mount = os.path.expanduser(str(mount))
    if os.path.isabs(mount):
        return [mount]
    return [os.path.abspath(mount), os.path.join(sched_dir, mount)]


def resolve_source(source, mounts) -> str:
    source = str(source if source is not None else "mount://").strip()
    if source.startswith("mount://"):
        rel = source[len("mount://") :].strip("/")
    elif source.startswith("file://"):
        return source[len("file://") :] or "/"
    elif os.path.isabs(source):
        # plain absolute filesystem path: use it as given
        return source
    else:
        rel = source.strip("/")
    paths = [os.path.join(m, rel) if rel else m for m in mounts]
    for p in paths:
        if os.path.isdir(p):
            return p
    return paths[0]


def list_files(root: str):
    """All regular files below root (following directory symlinks, but never
    re-entering a directory that is an ancestor of the current one), as
    POSIX-style relative paths sorted lexicographically."""
    paths = []

    def walk(abs_dir: str, rel_dir: str, ancestors: frozenset):
        try:
            entries = list(os.scandir(abs_dir))
        except OSError:
            return
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                if entry.is_dir(follow_symlinks=True):
                    real = os.path.realpath(entry.path)
                    if real not in ancestors:
                        walk(entry.path, rel, ancestors | {real})
                elif entry.is_file(follow_symlinks=True):
                    paths.append(rel)
            except OSError:
                continue

    if os.path.isdir(root):
        walk(root, "", frozenset({os.path.realpath(root)}))
    return sorted(paths)


# --------------------------------------------------------------------------- strategies

DEFAULT_MAX_PACK_BYTES = 1048576


def read_file(abs_path: str) -> bytes:
    with open(abs_path, "rb") as fh:
        return fh.read()


def sha256_tag(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class PerFileStrategy:
    """full / verify: one event per selected file with size and checksum.

    The full strategy is incremental: a file whose SHA-256 matches the copy
    already present in the destination state is skipped."""

    def __init__(self, kind: str, job_id: str, event: str, dest_state=None,
                 with_dest: bool = False):
        self.kind, self.job_id, self.event = kind, job_id, event
        self.with_dest = with_dest
        self.total = 0
        self.dest_state = dest_state or {}
        self.skipped = 0

    def process(self, rel: str, abs_path: str) -> None:
        data = read_file(abs_path)
        if self.kind in ("full", "verify"):
            digest = sha256_tag(data)
            if self.dest_state.get(rel) == digest:
                self.skipped += 1
                emit({"event": "FILE_SKIPPED_UNCHANGED", "job_id": self.job_id,
                      "path": rel, "hash": digest})
                return
        self.total += len(data)
        emit({"event": self.event, "job_id": self.job_id, "path": rel,
              "size": len(data), "checksum": sha256_tag(data)})

    def finish(self) -> dict:
        # verify only checks files; nothing is backed up, so no total_size.
        if self.kind == "verify":
            if not self.with_dest:
                return {}
            return {"files_skipped_unchanged": self.skipped,
                    "dest_state_files": len(self.dest_state)}
        return {"total_size": self.total, "files_skipped_unchanged": self.skipped,
                "dest_state_files": len(self.dest_state)}


class NoopStrategy:
    """Unknown strategy kinds (e.g. dry-run): selection only, no file work."""

    def __init__(self, kind: str):
        self.kind = kind

    def process(self, rel: str, abs_path: str) -> None:
        pass

    def finish(self) -> dict:
        return {}


class PackStrategy:
    """Greedy packing into tar archives of at most ``max_pack_bytes`` content.

    When existing packs are present in the destination (``pack-N.tar``), each
    newly built pack is compared with the existing pack of the same number:
    files stored there with identical content are skipped, and packs whose
    contents are identical are reported unchanged instead of created."""

    kind = "pack"

    def __init__(self, job_id: str, options: dict, timestamp: str,
                 old_packs=None, with_dest: bool = False):
        self.job_id, self.timestamp = job_id, timestamp
        limit = options.get("max_pack_bytes", DEFAULT_MAX_PACK_BYTES)
        try:
            self.limit = int(limit)
        except (TypeError, ValueError):
            self.limit = DEFAULT_MAX_PACK_BYTES
        self.old_packs = old_packs or {}  # index -> OldPack
        self.with_dest = with_dest
        self.index = 0
        self.entries = []  # (name, bytes) of the open pack
        self.size = 0
        self.total = 0
        self.skipped = 0

    def start(self) -> None:
        for idx in sorted(self.old_packs):
            old = self.old_packs[idx]
            emit({"event": "PACK_LOADED", "job_id": self.job_id, "name": old.name,
                  "files_total": len(old.members), "checksum": old.checksum})

    def _unchanged(self) -> bool:
        old = self.old_packs.get(self.index)
        return old is not None and old.members == self.entries

    def process(self, rel: str, abs_path: str, next_size=None) -> None:
        data = read_file(abs_path)
        if self.entries and self.size + len(data) > self.limit:
            self._finalize()
        if not self.entries:
            self.index += 1
        old = self.old_packs.get(self.index)
        self.entries.append((rel, data))
        self.size += len(data)
        self.total += len(data)
        if old is not None and old.lookup.get(rel) == data:
            self.skipped += 1
            emit({"event": "PACK_SKIP_UNCHANGED", "job_id": self.job_id,
                  "pack_id": self.index, "path": rel, "size": len(data),
                  "hash": sha256_tag(data)})
        else:
            emit({"event": "FILE_PACKED", "job_id": self.job_id, "pack_id": self.index,
                  "path": rel, "size": len(data)})
        # Packs (unchanged or not) are closed lazily, once the next selected
        # file does not fit, or at the end of the job.

    def _finalize(self) -> None:
        name = f"pack-{self.index}.tar"
        old = self.old_packs.get(self.index)
        if self._unchanged():
            emit({"event": "PACK_UNCHANGED", "job_id": self.job_id, "name": name,
                  "checksum": old.checksum})
            self.entries, self.size = [], 0
            return
        raw = build_tar(self.entries)
        ev = {"event": "PACK_UPDATED" if old is not None else "PACK_CREATED",
              "job_id": self.job_id, "name": name, "size": self.size,
              "timestamp": self.timestamp, "checksum": sha256_tag(raw),
              "tar_size": len(raw)}
        if old is not None:
            ev["old_size"] = old.size
            ev["old_checksum"] = old.checksum
        emit(ev)
        self.entries, self.size = [], 0

    def finish(self) -> dict:
        if self.entries:
            self._finalize()
        out = {"packs": self.index, "total_size": self.total}
        if self.with_dest:
            out["files_skipped_unchanged"] = self.skipped
            out["dest_state_files"] = 0
        return out


def build_tar(entries) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data in entries:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class OldPack:
    def __init__(self, name: str, raw: bytes, members):
        self.name = name
        self.checksum = sha256_tag(raw)
        self.members = members  # list of (name, bytes) in archive order
        self.lookup = dict(members)
        self.size = sum(len(d) for _, d in members)


PACK_NAME_RE = re.compile(r"pack-(\d+)\.tar")


def load_old_packs(dest_dir, job_id: str) -> dict:
    """Existing ``pack-N.tar`` archives of a job, keyed by N."""
    if dest_dir is None:
        return {}
    job_dir = os.path.join(dest_dir, job_id)
    packs = {}
    try:
        names = os.listdir(job_dir)
    except OSError:
        return {}
    for fname in names:
        m = PACK_NAME_RE.fullmatch(fname)
        if not m:
            continue
        path = os.path.join(job_dir, fname)
        try:
            raw = read_file(path)
            members = []
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
                for info in tf.getmembers():
                    if not info.isfile():
                        continue
                    fh = tf.extractfile(info)
                    members.append((info.name, fh.read() if fh else b""))
        except (OSError, tarfile.TarError):
            continue
        idx = int(m.group(1))
        if idx > 0 and idx not in packs:
            packs[idx] = OldPack(fname, raw, members)
    return packs


def make_strategy(job: dict, job_id: str, timestamp: str, dest_state=None,
                  dest_dir=None):
    spec = job.get("strategy")
    if spec is None:
        return None
    if not isinstance(spec, dict):
        spec = {"kind": spec}
    kind = str(spec.get("kind") or "").strip()
    options = spec.get("options") if isinstance(spec.get("options"), dict) else {}
    if kind == "full":
        return PerFileStrategy(kind, job_id, "FILE_BACKED_UP", dest_state)
    if kind == "verify":
        return PerFileStrategy(kind, job_id, "FILE_VERIFIED", dest_state,
                               job.get("destination") is not None)
    if kind == "pack":
        return PackStrategy(job_id, options, timestamp,
                            load_old_packs(dest_dir, job_id), dest_dir is not None)
    return NoopStrategy(kind)


# --------------------------------------------------------------------------- destination


def resolve_destination(destination, backup_root):
    """Directory holding the destination for a job, or None when unknown.

    ``backup://<rel>`` (and any other relative form) is resolved against the
    --backup directory; without --backup there are no existing backups."""
    if backup_root is None or destination is None:
        return None
    dest = str(destination).strip()
    if dest.startswith("backup://"):
        rel = dest[len("backup://") :].strip("/")
    elif dest.startswith("file://"):
        return dest[len("file://") :] or "/"
    elif "://" in dest:
        rel = dest.split("://", 1)[1].strip("/")
    elif os.path.isabs(dest):
        return dest
    else:
        rel = dest.strip("/")
    return os.path.join(backup_root, rel) if rel else backup_root


def load_dest_state(dest_dir, job_id: str) -> dict:
    """Map of relative path -> sha256 tag for existing backups of a job.

    Pack archives (``.tar``) are not tracked."""
    if dest_dir is None:
        return {}
    job_dir = os.path.join(dest_dir, job_id)
    state = {}
    for rel in list_files(job_dir):
        if rel.lower().endswith(".tar"):
            continue
        try:
            state[rel] = sha256_tag(read_file(os.path.join(job_dir, *rel.split("/"))))
        except OSError:
            continue
    return state


# --------------------------------------------------------------------------- main


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Backup scheduler (simulation)")
    ap.add_argument("--schedule", required=True)
    ap.add_argument("--now", required=True)
    ap.add_argument("--duration", type=float, default=24.0)
    ap.add_argument("--mount", default=None)
    ap.add_argument("--backup", default=None)
    args = ap.parse_args(argv)

    with open(args.schedule, "r", encoding="utf-8") as fh:
        data = load_yaml(fh.read()) or {}
    tz_name = data.get("timezone") or "UTC"
    tz = ZoneInfo(str(tz_name))
    jobs = data.get("jobs") or []

    mounts = mount_candidates(args.mount, args.schedule)
    backup_root = os.path.abspath(os.path.expanduser(args.backup)) if args.backup else None
    start = parse_now(args.now, tz)
    end = start + timedelta(hours=args.duration)

    # `destination` is required for every job (checkpoint 3), regardless of
    # whether a --backup directory is given or the job is eligible.
    missing = [str(j.get("id")) for j in jobs
               if isinstance(j, dict) and j.get("destination") in (None, "")]
    if missing:
        sys.stderr.write("error: job(s) missing required 'destination': "
                         + ", ".join(missing) + "\n")
        return 2

    emit({"event": "SCHEDULE_PARSED", "timezone": tz_name, "jobs_total": len(jobs)})

    due = []
    for job in jobs:
        if job.get("enabled", True) is False:
            continue
        # one run per trigger occurrence inside the window
        for trig in triggers(job, tz, start, end):
            due.append((trig, str(job.get("id")), job))
    due.sort(key=lambda x: (x[1], x[0]))  # by id, then chronologically

    for trig, job_id, job in due:
        excludes = [str(p) for p in (job.get("exclude") or [])]
        compiled = [(p, glob_to_regex(p)) for p in excludes]
        emit({
            "event": "JOB_ELIGIBLE",
            "job_id": job_id,
            "kind": str((job.get("when") or {}).get("kind")),
            "now_local": fmt_local(trig.astimezone(tz)),
        })
        emit({"event": "JOB_STARTED", "job_id": job_id, "exclude_count": len(excludes)})
        dest_dir = resolve_destination(job.get("destination"), backup_root)
        dest_state = load_dest_state(dest_dir, job_id)
        if dest_state:
            emit({"event": "DEST_STATE_LOADED", "job_id": job_id, "files_total": len(dest_state)})
        runner = make_strategy(job, job_id, fmt_local(trig.astimezone(tz)), dest_state,
                               dest_dir)
        if runner is not None:
            emit({"event": "STRATEGY_SELECTED", "job_id": job_id, "kind": runner.kind})
            if hasattr(runner, "start"):
                runner.start()
        root = resolve_source(job.get("source"), mounts)
        files = [(path, next((p for p, rx in compiled if rx.fullmatch(path)), None))
                 for path in list_files(root)]
        chosen = [path for path, match in files if match is None]
        upcoming = {path: (chosen[i + 1] if i + 1 < len(chosen) else None)
                    for i, path in enumerate(chosen)}
        selected = excluded = 0
        if isinstance(runner, PackStrategy) and runner.with_dest:
            # Incremental pack jobs report exclusions before packing starts.
            for path, match in files:
                if match is not None:
                    excluded += 1
                    emit({"event": "FILE_EXCLUDED", "job_id": job_id, "path": path,
                          "pattern": match})
            files = [(path, match) for path, match in files if match is None]
        for path, match in files:
            if match is None:
                selected += 1
                emit({"event": "FILE_SELECTED", "job_id": job_id, "path": path})
                if runner is not None:
                    abs_path = os.path.join(root, *path.split("/"))
                    if isinstance(runner, PackStrategy):
                        nxt = upcoming[path]
                        next_size = None
                        if nxt is not None:
                            try:
                                next_size = os.path.getsize(
                                    os.path.join(root, *nxt.split("/")))
                            except OSError:
                                next_size = None
                        runner.process(path, abs_path, next_size)
                    else:
                        runner.process(path, abs_path)
            else:
                excluded += 1
                emit({"event": "FILE_EXCLUDED", "job_id": job_id, "path": path, "pattern": match})
        done = {"event": "JOB_COMPLETED", "job_id": job_id, "selected": selected, "excluded": excluded}
        if runner is not None:
            done.update(runner.finish())
        emit(done)
    return 0


if __name__ == "__main__":
    sys.exit(main())
