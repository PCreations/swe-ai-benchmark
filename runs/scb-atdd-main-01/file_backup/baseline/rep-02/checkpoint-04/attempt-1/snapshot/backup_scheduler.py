#!/usr/bin/env python3
"""Single-run backup scheduler (simulation).

Parses a YAML schedule, determines which jobs are due within a time window,
simulates running them (file selection / exclusion) and writes an event
history as JSON Lines to stdout.
"""
import argparse
import datetime as dt
import hashlib
import io
import json
import os
import re
import sys
import tarfile

import yaml

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # type: ignore

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
VALID_KINDS = ("daily", "weekly", "once")
MOUNT_PREFIX = "mount://"
BACKUP_PREFIX = "backup://"
VALID_STRATEGIES = ("full", "pack", "verify")
DEFAULT_MAX_PACK_BYTES = 1048576


class ScheduleError(Exception):
    pass


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def emit(event):
    sys.stdout.write(json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------

def floor_minute(t):
    return t.replace(second=0, microsecond=0)


def parse_now(value, tz):
    s = value.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    s = s.replace(" ", "T", 1) if "T" not in s and " " in s else s
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        raise ScheduleError("invalid --now timestamp: %r" % value)
    if t.tzinfo is None:
        t = t.replace(tzinfo=tz)
    return floor_minute(t)


def format_local(t):
    off = t.utcoffset() or dt.timedelta(0)
    base = t.strftime("%Y-%m-%dT%H:%M:%S")
    if off == dt.timedelta(0):
        return base + "Z"
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return "%s%s%02d:%02d" % (base, sign, total // 3600, (total % 3600) // 60)


def parse_hhmm(value, job_id):
    if isinstance(value, int) and not isinstance(value, bool):
        # YAML 1.1 sexagesimal: unquoted 13:45 -> 825
        h, m = divmod(value, 60)
    elif isinstance(value, str):
        mt = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*", value)
        if not mt:
            raise ScheduleError("job %r: invalid 'at' time %r" % (job_id, value))
        h, m = int(mt.group(1)), int(mt.group(2))
    else:
        raise ScheduleError("job %r: invalid 'at' time %r" % (job_id, value))
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ScheduleError("job %r: invalid 'at' time %r" % (job_id, value))
    return h, m


def parse_once(value, job_id, tz):
    if isinstance(value, dt.datetime):
        t = value
    elif isinstance(value, dt.date):
        t = dt.datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            t = dt.datetime.fromisoformat(s)
        except ValueError:
            raise ScheduleError("job %r: invalid once 'at' %r" % (job_id, value))
    else:
        raise ScheduleError("job %r: invalid once 'at' %r" % (job_id, value))
    if t.tzinfo is None:
        t = t.replace(tzinfo=tz)
    return floor_minute(t)


def localize(naive, tz):
    """Attach tz to a naive local wall time, normalising nonexistent times."""
    aware = naive.replace(tzinfo=tz)
    return aware.astimezone(dt.timezone.utc).astimezone(tz)


def trigger_times(job, start, end, tz):
    """Yield all trigger datetimes (aware, in tz) with start <= t <= end."""
    when = job["when"]
    kind = when["kind"]
    if kind == "once":
        t = when["_once"]
        if start <= t <= end:
            yield t.astimezone(tz)
        return
    h, m = when["_hm"]
    days = when.get("_days")
    d = start.astimezone(tz).date() - dt.timedelta(days=1)
    last = end.astimezone(tz).date() + dt.timedelta(days=1)
    while d <= last:
        if kind == "daily" or d.weekday() in days:
            t = localize(dt.datetime(d.year, d.month, d.day, h, m), tz)
            if start <= t <= end:
                yield t
        d += dt.timedelta(days=1)


# --------------------------------------------------------------------------
# Glob matching
# --------------------------------------------------------------------------

_glob_cache = {}


def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # '**'
                j = i + 2
                while j < n and pattern[j] == "*":
                    j += 1
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    # '**/' -> zero or more directories
                    out.append("(?:.*/)?")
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
                neg = False
                if body and body[0] in "!^":
                    neg = True
                    body = body[1:]
                body = body.replace("\\", "\\\\")
                if body.startswith("^"):
                    body = "\\" + body
                body = body.replace("[", "\\[")
                out.append("[" + ("^/" if neg else "") + body + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z", re.DOTALL)


def glob_match(pattern, path):
    rx = _glob_cache.get(pattern)
    if rx is None:
        rx = _glob_cache[pattern] = glob_to_regex(pattern)
    return rx.match(path) is not None


# --------------------------------------------------------------------------
# Schedule parsing
# --------------------------------------------------------------------------

def parse_strategy(strategy, job_id):
    if strategy is None:
        return None
    if isinstance(strategy, str):
        strategy = {"kind": strategy}
    if not isinstance(strategy, dict):
        raise ScheduleError("job %r: 'strategy' must be a mapping" % job_id)
    kind = strategy.get("kind")
    if isinstance(kind, str):
        kind = kind.strip().lower()
    if kind not in VALID_STRATEGIES:
        raise ScheduleError("job %r: invalid strategy kind %r" % (job_id, kind))
    options = strategy.get("options")
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ScheduleError("job %r: strategy 'options' must be a mapping" % job_id)
    result = {"kind": kind, "options": dict(options)}
    if kind == "pack":
        mpb = options.get("max_pack_bytes", DEFAULT_MAX_PACK_BYTES)
        if mpb is None:
            mpb = DEFAULT_MAX_PACK_BYTES
        if isinstance(mpb, str) and mpb.strip().isdigit():
            mpb = int(mpb.strip())
        if isinstance(mpb, float) and mpb.is_integer():
            mpb = int(mpb)
        if isinstance(mpb, bool) or not isinstance(mpb, int) or mpb <= 0:
            raise ScheduleError("job %r: invalid max_pack_bytes %r" % (job_id, mpb))
        result["max_pack_bytes"] = mpb
    return result


def load_schedule(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except OSError as e:
        raise ScheduleError("cannot read schedule: %s" % e)
    except yaml.YAMLError as e:
        raise ScheduleError("invalid YAML: %s" % e)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ScheduleError("schedule must be a mapping")

    tz_name = data.get("timezone")
    if tz_name is None:
        tz_name = "UTC"
    if not isinstance(tz_name, str) or not tz_name.strip():
        raise ScheduleError("invalid timezone: %r" % (tz_name,))
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ScheduleError("unknown timezone: %r" % tz_name)

    jobs = data.get("jobs")
    if jobs is None:
        jobs = []
    if not isinstance(jobs, list):
        raise ScheduleError("'jobs' must be a list")

    seen = set()
    parsed = []
    for idx, job in enumerate(jobs):
        if not isinstance(job, dict):
            raise ScheduleError("job #%d must be a mapping" % idx)
        job_id = job.get("id")
        if job_id is None or isinstance(job_id, (dict, list)):
            raise ScheduleError("job #%d: missing or invalid 'id'" % idx)
        job_id = str(job_id)
        if job_id in seen:
            raise ScheduleError("duplicate job id %r" % job_id)
        seen.add(job_id)
        job = dict(job)
        job["id"] = job_id

        enabled = job.get("enabled", True)
        if enabled is None:
            enabled = True
        if not isinstance(enabled, bool):
            raise ScheduleError("job %r: 'enabled' must be boolean" % job_id)
        job["enabled"] = enabled

        when = job.get("when")
        if not isinstance(when, dict):
            raise ScheduleError("job %r: missing 'when'" % job_id)
        when = dict(when)
        kind = when.get("kind")
        if isinstance(kind, str):
            kind = kind.strip().lower()
        if kind not in VALID_KINDS:
            raise ScheduleError("job %r: invalid kind %r" % (job_id, kind))
        when["kind"] = kind
        if "at" not in when:
            raise ScheduleError("job %r: missing 'at'" % job_id)
        if kind == "once":
            when["_once"] = parse_once(when["at"], job_id, tz)
        else:
            when["_hm"] = parse_hhmm(when["at"], job_id)
        if kind == "weekly":
            days = when.get("days")
            if isinstance(days, str):
                days = [days]
            if not isinstance(days, list) or not days:
                raise ScheduleError("job %r: weekly requires 'days'" % job_id)
            ds = set()
            for d in days:
                if not isinstance(d, str) or d.strip().lower()[:3] not in DAY_NAMES \
                        or len(d.strip()) != 3:
                    raise ScheduleError("job %r: invalid day %r" % (job_id, d))
                ds.add(DAY_NAMES.index(d.strip().lower()))
            when["_days"] = ds
        job["when"] = when

        source = job.get("source", MOUNT_PREFIX)
        if source is None:
            source = MOUNT_PREFIX
        if not isinstance(source, str) or not source.startswith(MOUNT_PREFIX):
            raise ScheduleError("job %r: invalid source %r" % (job_id, source))
        job["source"] = source

        dest = job.get("destination")
        if not isinstance(dest, str) or not dest.startswith(BACKUP_PREFIX):
            raise ScheduleError("job %r: missing or invalid destination %r" % (job_id, dest))
        rel_dest = dest[len(BACKUP_PREFIX):].strip("/")
        if any(part == ".." for part in rel_dest.split("/")):
            raise ScheduleError("job %r: invalid destination %r" % (job_id, dest))
        job["destination"] = dest

        exclude = job.get("exclude")
        if exclude is None:
            exclude = []
        if isinstance(exclude, str):
            exclude = [exclude]
        if not isinstance(exclude, list):
            raise ScheduleError("job %r: 'exclude' must be a list" % job_id)
        job["exclude"] = [str(p) for p in exclude]

        job["strategy"] = parse_strategy(job.get("strategy"), job_id)

        parsed.append(job)
    return tz_name, tz, parsed


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

def list_files(root):
    files = []
    if not os.path.isdir(root):
        return files
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        for name in filenames:
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            files.append(rel.replace(os.sep, "/"))
    files.sort()
    return files


def source_root(mount, source):
    rel = source[len(MOUNT_PREFIX):].strip("/")
    return os.path.join(mount, rel) if rel else mount


def dest_root(backup, destination, job_id):
    if backup is None:
        return None
    rel = destination[len(BACKUP_PREFIX):].strip("/")
    base = os.path.join(backup, *rel.split("/")) if rel else backup
    return os.path.join(base, job_id)


def load_dest_state(root):
    """Map relative path -> checksum for files already backed up."""
    state = {}
    if root is None:
        return state
    for rel in list_files(root):
        if rel.lower().endswith(".tar"):
            continue
        full = os.path.join(root, *rel.split("/"))
        try:
            state[rel] = file_digest(full)[1]
        except OSError:
            continue
    return state


def file_digest(full_path):
    h = hashlib.sha256()
    size = 0
    with open(full_path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return size, "sha256:" + h.hexdigest()


_PACK_NAME_RE = re.compile(r"pack-([1-9]\d*)\.tar\Z")


def load_existing_packs(root):
    """Return {index: pack_info} for pack-N.tar files in the destination."""
    packs = {}
    if root is None or not os.path.isdir(root):
        return packs
    for name in os.listdir(root):
        mt = _PACK_NAME_RE.match(name)
        full = os.path.join(root, name)
        if not mt or not os.path.isfile(full):
            continue
        try:
            with open(full, "rb") as f:
                raw = f.read()
            members = {}
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tar:
                for info in tar:
                    if not info.isfile():
                        continue
                    fobj = tar.extractfile(info)
                    data = fobj.read() if fobj is not None else b""
                    arc = info.name
                    while arc.startswith("./"):
                        arc = arc[2:]
                    members[arc] = (len(data),
                                    "sha256:" + hashlib.sha256(data).hexdigest())
        except (OSError, tarfile.TarError, EOFError):
            continue
        packs[int(mt.group(1))] = {
            "name": name,
            "checksum": "sha256:" + hashlib.sha256(raw).hexdigest(),
            "members": members,
            "size": sum(sz for sz, _ in members.values()),
        }
    return dict(sorted(packs.items()))


class Packer(object):
    def __init__(self, job_id, max_bytes, timestamp, existing=None):
        self.job_id = job_id
        self.max_bytes = max_bytes
        self.timestamp = timestamp
        self.existing = existing or {}
        self.index = 0
        self.packs = 0
        self.skipped = 0
        self._reset()

    def _reset(self):
        self.entries = []  # (arcname, full_path, size)
        self.content = 0
        self.all_unchanged = True

    def add(self, rel, full_path, next_size=None):
        size = os.path.getsize(full_path)
        if self.entries and self.content + size > self.max_bytes:
            self.finalize()
        if not self.entries:
            self.index += 1
        old = self.existing.get(self.index)
        unchanged = False
        digest = None
        if old is not None and rel in old["members"]:
            size, digest = file_digest(full_path)
            unchanged = old["members"][rel] == (size, digest)
        self.entries.append((rel, full_path, size))
        self.content += size
        if unchanged:
            self.skipped += 1
            emit({"event": "PACK_SKIP_UNCHANGED", "job_id": self.job_id,
                  "pack_id": self.index, "path": rel, "size": size,
                  "hash": digest})
        else:
            self.all_unchanged = False
            emit({"event": "FILE_PACKED", "job_id": self.job_id, "path": rel,
                  "size": size, "pack_id": self.index})
        # Close an unchanged pack as soon as it is known to be complete.
        if self._is_unchanged() and (next_size is None
                                     or self.content + next_size > self.max_bytes):
            self.finalize()
        return size

    def _is_unchanged(self):
        old = self.existing.get(self.index)
        if old is None or not self.entries or not self.all_unchanged:
            return False
        return len(self.entries) == len(old["members"]) and \
            all(rel in old["members"] for rel, _, _ in self.entries)

    def finalize(self):
        if not self.entries:
            return
        old = self.existing.get(self.index)
        name = "pack-%d.tar" % self.index
        if self._is_unchanged():
            emit({"event": "PACK_UNCHANGED", "job_id": self.job_id,
                  "name": name, "checksum": old["checksum"]})
            self.packs += 1
            self._reset()
            return
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tar:
            for rel, full_path, size in self.entries:
                with open(full_path, "rb") as f:
                    data = f.read()
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mtime = 0
                info.mode = 0o644
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.type = tarfile.REGTYPE
                tar.addfile(info, io.BytesIO(data))
        raw = buf.getvalue()
        ev = {"event": "PACK_CREATED" if old is None else "PACK_UPDATED",
              "job_id": self.job_id, "name": name, "size": self.content,
              "timestamp": self.timestamp,
              "checksum": "sha256:" + hashlib.sha256(raw).hexdigest(),
              "tar_size": len(raw)}
        if old is not None:
            ev["old_size"] = old["size"]
            ev["old_checksum"] = old["checksum"]
        emit(ev)
        self.packs += 1
        self._reset()


def run_job(job, mount, when, backup=None):
    job_id = job["id"]
    patterns = job["exclude"]
    strategy = job.get("strategy")
    kind = strategy["kind"] if strategy else None
    emit({"event": "JOB_STARTED", "job_id": job_id, "exclude_count": len(patterns)})
    droot = dest_root(backup, job["destination"], job_id)
    state = load_dest_state(droot)
    if state:
        emit({"event": "DEST_STATE_LOADED", "job_id": job_id,
              "files_total": len(state)})
    skipped = 0
    if strategy:
        emit({"event": "STRATEGY_SELECTED", "job_id": job_id, "kind": kind})
    packer = None
    if kind == "pack":
        existing = load_existing_packs(droot)
        for pack in existing.values():
            emit({"event": "PACK_LOADED", "job_id": job_id, "name": pack["name"],
                  "files_total": len(pack["members"]),
                  "checksum": pack["checksum"]})
        packer = Packer(job_id, strategy["max_pack_bytes"], format_local(when),
                        existing)
    root = source_root(mount, job["source"])
    selected = excluded = total_size = 0
    paths = list_files(root)
    hits = []
    for path in paths:
        hit = None
        for p in patterns:
            if glob_match(p, path):
                hit = p
                break
        hits.append(hit)
    sel_idx = [i for i, h in enumerate(hits) if h is None]
    next_sel = dict(zip(sel_idx, sel_idx[1:]))
    for i, path in enumerate(paths):
        hit = hits[i]
        if hit is not None:
            excluded += 1
            emit({"event": "FILE_EXCLUDED", "job_id": job_id, "path": path,
                  "pattern": hit})
            continue
        selected += 1
        emit({"event": "FILE_SELECTED", "job_id": job_id, "path": path})
        full_path = os.path.join(root, *path.split("/"))
        if kind in ("full", "verify"):
            size, checksum = file_digest(full_path)
            if state.get(path) == checksum:
                skipped += 1
                emit({"event": "FILE_SKIPPED_UNCHANGED", "job_id": job_id,
                      "path": path, "hash": checksum})
                continue
            total_size += size
            emit({"event": "FILE_BACKED_UP" if kind == "full" else "FILE_VERIFIED",
                  "job_id": job_id, "path": path, "size": size,
                  "checksum": checksum})
        elif kind == "pack":
            nxt = next_sel.get(i)
            next_size = None
            if nxt is not None:
                next_size = os.path.getsize(
                    os.path.join(root, *paths[nxt].split("/")))
            total_size += packer.add(path, full_path, next_size)
    done = {"event": "JOB_COMPLETED", "job_id": job_id, "selected": selected,
            "excluded": excluded}
    if packer is not None:
        packer.finalize()
        done["packs"] = packer.packs
        skipped = packer.skipped
    if strategy:
        done["total_size"] = total_size
        done["files_skipped_unchanged"] = skipped
        done["dest_state_files"] = len(state)
    emit(done)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backup scheduler (simulation)")
    ap.add_argument("--schedule", required=True)
    ap.add_argument("--now", required=True)
    ap.add_argument("--duration", type=float, default=24.0)
    ap.add_argument("--mount", default=".")
    ap.add_argument("--backup", default=None)
    args = ap.parse_args(argv)

    try:
        if args.duration < 0:
            raise ScheduleError("--duration must be >= 0")
        tz_name, tz, jobs = load_schedule(args.schedule)
        start = parse_now(args.now, tz)
        end = floor_minute(start + dt.timedelta(hours=args.duration))
    except ScheduleError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2

    emit({"event": "SCHEDULE_PARSED", "timezone": tz_name, "jobs_total": len(jobs)})

    occurrences = []
    for job in jobs:
        if not job["enabled"]:
            continue
        for t in trigger_times(job, start, end, tz):
            occurrences.append((t.astimezone(dt.timezone.utc), job["id"], t, job))
    occurrences.sort(key=lambda o: (o[0], o[1]))

    for _, job_id, t, job in occurrences:
        emit({"event": "JOB_ELIGIBLE", "job_id": job_id, "kind": job["when"]["kind"],
              "now_local": format_local(t)})
        run_job(job, args.mount, t, args.backup)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
