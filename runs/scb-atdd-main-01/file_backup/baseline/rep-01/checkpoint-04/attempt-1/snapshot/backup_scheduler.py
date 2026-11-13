#!/usr/bin/env python3
"""Single-run backup scheduler (simulation).

Parses a YAML schedule, determines which jobs are due within a time window,
simulates running them (file selection with exclusion rules) and emits an
event history as JSON Lines on stdout.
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
MOUNT_PREFIX = "mount://"
BACKUP_PREFIX = "backup://"
STRATEGY_KINDS = ("full", "pack", "verify")
DEFAULT_MAX_PACK_BYTES = 1048576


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
    dest = j.get("destination")
    if dest is None or not isinstance(dest, str) or not dest.strip():
        raise ScheduleError("job %s: missing or invalid 'destination'" % job_id)
    job["destination"] = dest.strip()
    job["strategy"] = parse_strategy(j.get("strategy"), job_id)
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


def parse_strategy(value, job_id):
    if value is None:
        return None
    if isinstance(value, str):
        value = {"kind": value}
    if not isinstance(value, dict):
        raise ScheduleError("job %s: 'strategy' must be a mapping" % job_id)
    kind = str(value.get("kind", "")).strip().lower()
    if kind not in STRATEGY_KINDS:
        raise ScheduleError("job %s: invalid strategy kind %r" % (job_id, value.get("kind")))
    options = value.get("options") or {}
    if not isinstance(options, dict):
        raise ScheduleError("job %s: strategy 'options' must be a mapping" % job_id)
    strat = {"kind": kind, "options": options}
    if kind == "pack":
        mpb = options.get("max_pack_bytes", DEFAULT_MAX_PACK_BYTES)
        if mpb is None:
            mpb = DEFAULT_MAX_PACK_BYTES
        if isinstance(mpb, bool):
            raise ScheduleError("job %s: invalid max_pack_bytes %r" % (job_id, mpb))
        try:
            mpb_i = int(mpb)
        except (TypeError, ValueError):
            raise ScheduleError("job %s: invalid max_pack_bytes %r" % (job_id, mpb))
        if isinstance(mpb, float) and mpb != mpb_i:
            raise ScheduleError("job %s: invalid max_pack_bytes %r" % (job_id, mpb))
        if mpb_i <= 0:
            raise ScheduleError("job %s: max_pack_bytes must be positive" % job_id)
        strat["max_pack_bytes"] = mpb_i
    return strat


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


def resolve_destination(dest, backup_root, job_id):
    if backup_root is None:
        return None
    s = str(dest)
    if s.startswith(BACKUP_PREFIX):
        s = s[len(BACKUP_PREFIX):]
    s = s.strip("/")
    base = os.path.join(backup_root, s) if s else backup_root
    return os.path.join(base, job_id)


def load_dest_state(job_dir):
    """Map relative path -> sha256 tag for existing (non-.tar) backups."""
    state = {}
    if job_dir is None or not os.path.isdir(job_dir):
        return state
    for rel in list_files(job_dir):
        if rel.lower().endswith(".tar"):
            continue
        state[rel] = sha256_tag(read_file(os.path.join(job_dir, rel)))
    return state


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


def read_file(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def sha256_tag(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


PACK_NAME_RE = re.compile(r"pack-(\d+)\.tar\Z")


def load_existing_packs(job_dir):
    """Return {pack_index: {"name", "checksum", "size", "members": {path: (size, hash)}}}."""
    packs = {}
    if job_dir is None or not os.path.isdir(job_dir):
        return packs
    try:
        names = os.listdir(job_dir)
    except OSError:
        return packs
    for name in names:
        m = PACK_NAME_RE.match(name)
        full = os.path.join(job_dir, name)
        if not m or not os.path.isfile(full):
            continue
        raw = read_file(full)
        members = {}
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
                for info in tf.getmembers():
                    if not info.isfile():
                        continue
                    fh = tf.extractfile(info)
                    data = fh.read() if fh is not None else b""
                    members[info.name] = (len(data), sha256_tag(data))
        except (tarfile.TarError, OSError, EOFError):
            continue
        packs[int(m.group(1))] = {
            "name": name,
            "checksum": sha256_tag(raw),
            "size": sum(v[0] for v in members.values()),
            "members": members,
        }
    return dict(sorted(packs.items()))


def build_tar(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for rel, data in entries:
            info = tarfile.TarInfo(name=rel)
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


class Packer:
    def __init__(self, job_id, limit, timestamp, existing=None):
        self.job_id = job_id
        self.limit = limit
        self.timestamp = timestamp
        self.existing = existing or {}
        self.index = 0
        self.entries = []
        self.size = 0
        self.count = 0
        self.unchanged = 0
        self.all_unchanged = True

    def add(self, rel, data):
        if self.entries and self.size + len(data) > self.limit:
            self.finalize()
        if not self.entries:
            self.index += 1
            self.all_unchanged = True
        self.entries.append((rel, data))
        self.size += len(data)
        old = self.existing.get(self.index)
        h = sha256_tag(data)
        if old is not None and old["members"].get(rel) == (len(data), h):
            self.unchanged += 1
            emit({"event": "PACK_SKIP_UNCHANGED", "job_id": self.job_id,
                  "pack_id": self.index, "path": rel, "size": len(data), "hash": h})
        else:
            self.all_unchanged = False
            emit({"event": "FILE_PACKED", "job_id": self.job_id, "path": rel,
                  "size": len(data), "pack_id": self.index})

    def is_complete_unchanged(self):
        old = self.existing.get(self.index)
        return (bool(self.entries) and old is not None and self.all_unchanged
                and len(self.entries) == len(old["members"])
                and set(r for r, _ in self.entries) == set(old["members"]))

    def finalize(self):
        if not self.entries:
            return
        name = "pack-%d.tar" % self.index
        old = self.existing.get(self.index)
        if self.is_complete_unchanged():
            emit({"event": "PACK_UNCHANGED", "job_id": self.job_id,
                  "name": name, "checksum": old["checksum"]})
        else:
            tar_bytes = build_tar(self.entries)
            ev = {
                "event": "PACK_CREATED" if old is None else "PACK_UPDATED",
                "job_id": self.job_id,
                "name": name,
                "size": self.size,
                "timestamp": self.timestamp,
                "checksum": sha256_tag(tar_bytes),
                "tar_size": len(tar_bytes),
            }
            if old is not None:
                ev["old_size"] = old["size"]
                ev["old_checksum"] = old["checksum"]
            emit(ev)
        self.count += 1
        self.entries = []
        self.size = 0


def run_job(job, mount, run_time="", backup_root=None):
    job_id = job["id"]
    strat = job.get("strategy")
    emit({"event": "JOB_STARTED", "job_id": job_id, "exclude_count": len(job["exclude"])})
    job_dir = resolve_destination(job["destination"], backup_root, job_id)
    dest_state = load_dest_state(job_dir)
    if dest_state:
        emit({"event": "DEST_STATE_LOADED", "job_id": job_id, "files_total": len(dest_state)})
    incremental = strat is not None and strat["kind"] != "pack"
    skipped = 0
    if strat is not None:
        emit({"event": "STRATEGY_SELECTED", "job_id": job_id, "kind": strat["kind"]})
    root = resolve_source(job["source"], mount)
    packer = None
    if strat is not None and strat["kind"] == "pack":
        existing = load_existing_packs(job_dir)
        for pack in existing.values():
            emit({"event": "PACK_LOADED", "job_id": job_id, "name": pack["name"],
                  "files_total": len(pack["members"]), "checksum": pack["checksum"]})
        packer = Packer(job_id, strat["max_pack_bytes"], run_time, existing)
    selected = excluded = total_size = 0
    files = list_files(root)
    next_size = {}
    if packer is not None:
        # Size of the next selected file after each position (lookahead).
        upcoming = None
        for rel in reversed(files):
            next_size[rel] = upcoming
            if first_match(rel, job["exclude"]) is None:
                try:
                    upcoming = os.path.getsize(os.path.join(root, rel))
                except OSError:
                    upcoming = 0
    for rel in files:
        pat = first_match(rel, job["exclude"])
        if pat is not None:
            excluded += 1
            emit({"event": "FILE_EXCLUDED", "job_id": job_id, "path": rel, "pattern": pat})
            continue
        selected += 1
        emit({"event": "FILE_SELECTED", "job_id": job_id, "path": rel})
        if strat is None:
            continue
        data = read_file(os.path.join(root, rel))
        if incremental:
            h = sha256_tag(data)
            if dest_state.get(rel) == h:
                skipped += 1
                emit({"event": "FILE_SKIPPED_UNCHANGED", "job_id": job_id,
                      "path": rel, "hash": h})
                continue
        total_size += len(data)
        if packer is not None:
            packer.add(rel, data)
            # A fully unchanged pack that cannot take the next file is closed now.
            nxt = next_size.get(rel)
            if (nxt is not None and packer.is_complete_unchanged()
                    and packer.size + nxt > packer.limit):
                packer.finalize()
        else:
            ev = "FILE_BACKED_UP" if strat["kind"] == "full" else "FILE_VERIFIED"
            emit({"event": ev, "job_id": job_id, "path": rel,
                  "size": len(data), "checksum": sha256_tag(data)})
    done = {"event": "JOB_COMPLETED", "job_id": job_id, "selected": selected, "excluded": excluded}
    if packer is not None:
        packer.finalize()
        done["packs"] = packer.count
        skipped = packer.unchanged
    if strat is not None:
        done["total_size"] = total_size
        done["files_skipped_unchanged"] = skipped
        done["dest_state_files"] = len(dest_state)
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
        run_job(job, args.mount, format_local(t.astimezone(tz)), args.backup)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
