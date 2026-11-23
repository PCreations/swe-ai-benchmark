#!/usr/bin/env python3
"""Single-run, CLI-driven backup scheduler (simulation only).

Reads a YAML schedule, determines which jobs are due within a time window,
simulates running them (file selection with exclusion rules), and writes the
event history as JSON Lines to stdout.
"""
import argparse
import hashlib
import io
import tarfile
import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta, timezone

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # type: ignore

import yaml

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
VALID_KINDS = ("daily", "weekly", "once")
VALID_STRATEGIES = ("full", "pack", "verify")
DEFAULT_MAX_PACK_BYTES = 1048576
MOUNT_PREFIX = "mount://"
BACKUP_PREFIX = "backup://"
PACK_NAME_RE = re.compile(r"(?:^|/)pack-\d+\.tar$")


class ScheduleError(Exception):
    pass


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def emit(event):
    sys.stdout.write(json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------

def floor_minute(dt):
    return dt.replace(second=0, microsecond=0)


def parse_now(value):
    s = value.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    s = s.replace("t", "T", 1) if "T" not in s and "t" in s else s
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise ScheduleError("invalid --now timestamp: %r" % value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return floor_minute(dt.astimezone(timezone.utc))


def format_local(dt):
    off = dt.utcoffset()
    base = dt.replace(tzinfo=None).isoformat(timespec="seconds")
    if off is None or off == timedelta(0):
        return base + "Z"
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return "%s%s%02d:%02d" % (base, sign, total // 3600, (total % 3600) // 60)


def parse_hhmm(value, job_id):
    if isinstance(value, int) and not isinstance(value, bool):
        # YAML 1.1 may parse unquoted 03:30 as sexagesimal int (210)
        h, m = divmod(value, 60)
    else:
        m_ = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*", str(value))
        if not m_:
            raise ScheduleError("job %r: invalid 'at' time %r" % (job_id, value))
        h, m = int(m_.group(1)), int(m_.group(2))
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ScheduleError("job %r: invalid 'at' time %r" % (job_id, value))
    return time(h, m)


def parse_once(value, tz, job_id):
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        s = str(value).strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            raise ScheduleError("job %r: invalid 'once' timestamp %r" % (job_id, value))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return floor_minute(dt.astimezone(timezone.utc))


def localize(d, t, tz):
    """Combine a local date and time in tz, returning a UTC datetime."""
    local = datetime(d.year, d.month, d.day, t.hour, t.minute, tzinfo=tz)
    # Round-trip through UTC to normalise non-existent (DST gap) times.
    return local.astimezone(timezone.utc)


def occurrences(job, start_utc, end_utc, tz):
    """Return sorted list of UTC trigger datetimes in [start_utc, end_utc]."""
    kind = job["kind"]
    result = set()
    if kind == "once":
        t = job["once_at"]
        if start_utc <= t <= end_utc:
            result.add(t)
        return sorted(result)
    start_local = start_utc.astimezone(tz).date() - timedelta(days=1)
    end_local = end_utc.astimezone(tz).date() + timedelta(days=1)
    d = start_local
    while d <= end_local:
        if kind == "daily" or d.weekday() in job["days"]:
            t = localize(d, job["at"], tz)
            if start_utc <= t <= end_utc:
                result.add(t)
        d += timedelta(days=1)
    return sorted(result)


# ---------------------------------------------------------------------------
# Glob matching
# ---------------------------------------------------------------------------

_glob_cache = {}


def _translate_class(pat, i):
    """Translate a [...] class starting at pat[i] == '['. Returns (regex, next_i) or None."""
    n = len(pat)
    j = i + 1
    negate = False
    if j < n and pat[j] in "!^":
        negate = True
        j += 1
    start = j
    if j < n and pat[j] == "]":
        j += 1
    while j < n and pat[j] != "]":
        j += 1
    if j >= n:
        return None
    body = pat[start:j]
    parts = []
    k = 0
    while k < len(body):
        c = body[k]
        if k + 2 < len(body) and body[k + 1] == "-":
            parts.append(re.escape(c) + "-" + re.escape(body[k + 2]))
            k += 3
        else:
            parts.append(re.escape(c))
            k += 1
    inner = "".join(parts)
    if negate:
        return "[^/" + inner + "]", j + 1
    return "(?!/)[" + inner + "]", j + 1


def glob_to_regex(pat):
    if pat in _glob_cache:
        return _glob_cache[pat]
    out = []
    i = 0
    n = len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            if i + 1 < n and pat[i + 1] == "*":
                j = i
                while j < n and pat[j] == "*":
                    j += 1
                at_seg_start = i == 0 or pat[i - 1] == "/"
                if at_seg_start and j < n and pat[j] == "/":
                    # "**/" -> zero or more directories
                    out.append("(?:.*/)?")
                    i = j + 1
                elif at_seg_start and j == n:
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
            r = _translate_class(pat, i)
            if r is None:
                out.append(re.escape(c))
                i += 1
            else:
                out.append(r[0])
                i = r[1]
        else:
            out.append(re.escape(c))
            i += 1
    rx = re.compile("\\A" + "".join(out) + "\\Z", re.DOTALL)
    _glob_cache[pat] = rx
    return rx


def first_match(path, patterns):
    for p in patterns:
        if glob_to_regex(p).match(path):
            return p
    return None


# ---------------------------------------------------------------------------
# Schedule parsing
# ---------------------------------------------------------------------------

def parse_strategy(raw, job_id):
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = {"kind": raw}
    if not isinstance(raw, dict):
        raise ScheduleError("job %r: 'strategy' must be a mapping" % job_id)
    kind = str(raw.get("kind", "")).strip().lower()
    if kind not in VALID_STRATEGIES:
        raise ScheduleError("job %r: invalid strategy kind %r" % (job_id, raw.get("kind")))
    options = raw.get("options") or {}
    if not isinstance(options, dict):
        raise ScheduleError("job %r: strategy 'options' must be a mapping" % job_id)
    strat = {"kind": kind, "options": options}
    if kind == "pack":
        mpb = options.get("max_pack_bytes", DEFAULT_MAX_PACK_BYTES)
        if mpb is None:
            mpb = DEFAULT_MAX_PACK_BYTES
        try:
            if isinstance(mpb, bool):
                raise ValueError
            if isinstance(mpb, float):
                if not mpb.is_integer():
                    raise ValueError
                mpb = int(mpb)
            else:
                mpb = int(str(mpb).strip())
        except (TypeError, ValueError):
            raise ScheduleError("job %r: invalid max_pack_bytes %r" % (job_id, options.get("max_pack_bytes")))
        if mpb <= 0:
            raise ScheduleError("job %r: max_pack_bytes must be > 0" % job_id)
        strat["max_pack_bytes"] = mpb
    return strat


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

    tz_name = data.get("timezone")
    if tz_name is None:
        tz_name = "UTC"
    tz_name = str(tz_name)
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ScheduleError("unknown timezone: %r" % tz_name)

    raw_jobs = data.get("jobs") or []
    if not isinstance(raw_jobs, list):
        raise ScheduleError("'jobs' must be a list")

    jobs = []
    for idx, rj in enumerate(raw_jobs):
        if not isinstance(rj, dict):
            raise ScheduleError("job #%d must be a mapping" % idx)
        job_id = rj.get("id")
        if job_id is None:
            raise ScheduleError("job #%d missing 'id'" % idx)
        job_id = str(job_id)
        enabled = rj.get("enabled", True)
        if enabled is None:
            enabled = True
        when = rj.get("when") or {}
        if not isinstance(when, dict):
            raise ScheduleError("job %r: 'when' must be a mapping" % job_id)
        kind = str(when.get("kind", "")).strip().lower()
        if kind not in VALID_KINDS:
            raise ScheduleError("job %r: invalid kind %r" % (job_id, when.get("kind")))
        exclude = rj.get("exclude") or []
        if isinstance(exclude, str):
            exclude = [exclude]
        exclude = [str(p) for p in exclude]
        job = {
            "id": job_id,
            "enabled": bool(enabled),
            "kind": kind,
            "source": str(rj.get("source", MOUNT_PREFIX) or MOUNT_PREFIX),
            "exclude": exclude,
        }
        dest = rj.get("destination")
        if dest is None or (isinstance(dest, str) and not dest.strip()):
            raise ScheduleError("job %r: missing 'destination'" % job_id)
        if not isinstance(dest, str):
            raise ScheduleError("job %r: 'destination' must be a string" % job_id)
        job["destination"] = dest.strip()
        job["strategy"] = parse_strategy(rj.get("strategy"), job_id)
        if job["enabled"]:
            at = when.get("at")
            if at is None:
                raise ScheduleError("job %r: missing 'at'" % job_id)
            if kind == "once":
                job["once_at"] = parse_once(at, tz, job_id)
            else:
                job["at"] = parse_hhmm(at, job_id)
            if kind == "weekly":
                days = when.get("days") or []
                if isinstance(days, str):
                    days = [days]
                parsed = set()
                for d in days:
                    key = str(d).strip().lower()[:3]
                    if key not in DAY_NAMES:
                        raise ScheduleError("job %r: invalid day %r" % (job_id, d))
                    parsed.add(DAY_NAMES.index(key))
                job["days"] = parsed
        jobs.append(job)
    return tz_name, tz, jobs


# ---------------------------------------------------------------------------
# File enumeration
# ---------------------------------------------------------------------------

def _candidate_roots(source, mount, base_dirs):
    """Yield candidate filesystem directories for a job source, best first."""
    src = source.strip()
    is_mount = src.startswith(MOUNT_PREFIX)
    if is_mount:
        rel = src[len(MOUNT_PREFIX):]
    elif re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", src):
        rel = src.split("://", 1)[1]
    else:
        rel = src
    if not is_mount and os.path.isabs(rel):
        yield rel
    rel_clean = rel.strip("/")
    mount_roots = [mount]
    if not os.path.isabs(mount):
        for b in base_dirs:
            mount_roots.append(os.path.join(b, mount))
    for m in mount_roots:
        yield os.path.join(m, rel_clean) if rel_clean else m
    if not is_mount and rel_clean:
        for b in base_dirs:
            yield os.path.join(b, rel)


def resolve_source(source, mount, base_dirs=()):
    first = None
    for cand in _candidate_roots(source, mount, base_dirs):
        if first is None:
            first = cand
        if os.path.exists(cand):
            return cand
    return first


def list_files(root):
    files = []
    if root is None:
        return files
    if os.path.isfile(root):
        return [os.path.basename(root)]
    if not os.path.isdir(root):
        return files
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            files.append(rel)
    files.sort()
    return files


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def file_digest(path):
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            h.update(chunk)
    return size, "sha256:" + h.hexdigest()


def build_tar(entries):
    """entries: list of (arcname, fullpath). Returns deterministic tar bytes."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for arcname, full in entries:
            with open(full, "rb") as fh:
                data = fh.read()
            info = tarfile.TarInfo(name=arcname)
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
    def __init__(self, job_id, max_bytes, timestamp, old_packs=None):
        self.job_id = job_id
        self.max_bytes = max_bytes
        self.timestamp = timestamp
        self.old_packs = old_packs or {}
        self.index = 0
        self.entries = []
        self.size = 0
        self.created = 0
        self.skipped = 0
        self.all_unchanged = True

    def _matches_old(self, old):
        return old is not None and self.all_unchanged and \
            set(r for r, _ in self.entries) == set(old["members"])

    def add(self, rel, full, size):
        if self.entries and self.size + size > self.max_bytes:
            self.finalize()
        if not self.entries:
            self.index += 1
            self.all_unchanged = True
        old = self.old_packs.get(self.index)
        self.entries.append((rel, full))
        self.size += size
        if old is not None and rel in old["members"]:
            osize, ohash = old["members"][rel]
            if osize == size:
                _, h = file_digest(full)
                if h == ohash:
                    self.skipped += 1
                    emit({"event": "PACK_SKIP_UNCHANGED", "job_id": self.job_id,
                          "pack_id": self.index, "path": rel, "size": size, "hash": h})
                    return
        self.all_unchanged = False
        emit({"event": "FILE_PACKED", "job_id": self.job_id, "path": rel,
              "size": size, "pack_id": self.index})

    def finalize(self):
        if not self.entries:
            return
        name = "pack-%d.tar" % self.index
        old = self.old_packs.get(self.index)
        if self._matches_old(old):
            emit({"event": "PACK_UNCHANGED", "job_id": self.job_id,
                  "name": name, "checksum": old["checksum"]})
        else:
            data = build_tar(self.entries)
            ev = {
                "event": "PACK_UPDATED" if old is not None else "PACK_CREATED",
                "job_id": self.job_id,
                "name": name,
                "size": self.size,
                "timestamp": self.timestamp,
                "checksum": "sha256:" + hashlib.sha256(data).hexdigest(),
                "tar_size": len(data),
            }
            if old is not None:
                ev["old_size"] = old["size"]
                ev["old_checksum"] = old["checksum"]
            emit(ev)
        self.created += 1
        self.entries = []
        self.size = 0
        self.all_unchanged = True


PACK_FILE_RE = re.compile(r"^pack-(\d+)\.tar$")


def load_packs(dest_dir):
    """Return {index: {name, members: {path: (size, hash)}, size, checksum}}."""
    packs = {}
    if dest_dir is None or not os.path.isdir(dest_dir):
        return packs
    for name in os.listdir(dest_dir):
        m = PACK_FILE_RE.match(name)
        full = os.path.join(dest_dir, name)
        if not m or not os.path.isfile(full):
            continue
        idx = int(m.group(1))
        try:
            with open(full, "rb") as fh:
                raw = fh.read()
        except OSError:
            continue
        members = {}
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
                for info in tf.getmembers():
                    if not info.isfile():
                        continue
                    arc = info.name
                    while arc.startswith("./"):
                        arc = arc[2:]
                    arc = arc.lstrip("/")
                    fobj = tf.extractfile(info)
                    data = fobj.read() if fobj is not None else b""
                    members[arc] = (len(data), "sha256:" + hashlib.sha256(data).hexdigest())
        except (tarfile.TarError, EOFError, OSError):
            members = {}
        packs[idx] = {
            "name": name,
            "members": members,
            "size": sum(sz for sz, _ in members.values()),
            "checksum": "sha256:" + hashlib.sha256(raw).hexdigest(),
        }
    return dict(sorted(packs.items()))


def resolve_destination(destination, job_id, backup_root):
    """Return the filesystem directory holding backups for this job, or None."""
    if backup_root is None:
        return None
    d = destination.strip()
    if d.startswith(BACKUP_PREFIX):
        rel = d[len(BACKUP_PREFIX):]
    elif re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", d):
        rel = d.split("://", 1)[1]
    else:
        rel = d
    rel = rel.strip("/")
    base = os.path.join(backup_root, rel) if rel else backup_root
    return os.path.join(base, job_id)


def load_dest_state(dest_dir):
    """Map relative path -> full path for existing backed-up files (packs ignored)."""
    state = {}
    if dest_dir is None or not os.path.isdir(dest_dir):
        return state
    for rel in list_files(dest_dir):
        if PACK_NAME_RE.search(rel):
            continue
        state[rel] = os.path.join(dest_dir, *rel.split("/"))
    return state


def run_job(job, mount, base_dirs=(), run_time=None, backup_root=None):
    job_id = job["id"]
    patterns = job["exclude"]
    strategy = job.get("strategy")
    emit({"event": "JOB_STARTED", "job_id": job_id, "exclude_count": len(patterns)})
    dest_dir = resolve_destination(job["destination"], job_id, backup_root)
    dest_state = load_dest_state(dest_dir)
    if dest_state:
        emit({"event": "DEST_STATE_LOADED", "job_id": job_id, "files_total": len(dest_state)})
    dest_hashes = {}
    skipped = 0
    kind = strategy["kind"] if strategy else None
    if strategy:
        emit({"event": "STRATEGY_SELECTED", "job_id": job_id, "kind": kind})
    packer = None
    root = resolve_source(job["source"], mount, base_dirs)
    selected = excluded = total_size = 0
    all_files = list_files(root)
    patterns_eff = patterns
    if kind == "pack":
        # Pack strategy: report exclusions first, then load existing packs,
        # then process the selected files.
        kept = []
        for rel in all_files:
            pat = first_match(rel, patterns)
            if pat is not None:
                excluded += 1
                emit({"event": "FILE_EXCLUDED", "job_id": job_id, "path": rel, "pattern": pat})
            else:
                kept.append(rel)
        all_files = kept
        patterns_eff = []
        old_packs = load_packs(dest_dir)
        for p in old_packs.values():
            emit({"event": "PACK_LOADED", "job_id": job_id, "name": p["name"],
                  "files_total": len(p["members"]), "checksum": p["checksum"]})
        packer = Packer(job_id, strategy["max_pack_bytes"], run_time or "", old_packs)
    for rel in all_files:
        pat = first_match(rel, patterns_eff)
        if pat is not None:
            excluded += 1
            emit({"event": "FILE_EXCLUDED", "job_id": job_id, "path": rel, "pattern": pat})
            continue
        selected += 1
        emit({"event": "FILE_SELECTED", "job_id": job_id, "path": rel})
        full = root if os.path.isfile(root) else os.path.join(root, *rel.split("/"))
        if kind != "pack" and rel in dest_state:
            size, checksum = file_digest(full)
            if rel not in dest_hashes:
                try:
                    dest_hashes[rel] = file_digest(dest_state[rel])[1]
                except OSError:
                    dest_hashes[rel] = None
            if dest_hashes[rel] == checksum:
                skipped += 1
                emit({"event": "FILE_SKIPPED_UNCHANGED", "job_id": job_id,
                      "path": rel, "hash": checksum})
                continue
        if kind is None:
            continue
        if kind == "pack":
            size = os.path.getsize(full)
            total_size += size
            packer.add(rel, full, size)
        else:
            size, checksum = file_digest(full)
            total_size += size
            emit({
                "event": "FILE_BACKED_UP" if kind == "full" else "FILE_VERIFIED",
                "job_id": job_id, "path": rel, "size": size, "checksum": checksum,
            })
    done = {"event": "JOB_COMPLETED", "job_id": job_id, "selected": selected, "excluded": excluded}
    if packer is not None:
        packer.finalize()
        done["packs"] = packer.created
        skipped += packer.skipped
    if kind in ("full", "pack"):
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
        now = parse_now(args.now)
        if args.duration < 0:
            raise ScheduleError("--duration must be >= 0")
        tz_name, tz, jobs = load_schedule(args.schedule)
    except ScheduleError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1

    base_dirs = [os.path.dirname(os.path.abspath(args.schedule)), os.getcwd()]
    end = floor_minute(now + timedelta(hours=args.duration))

    emit({"event": "SCHEDULE_PARSED", "timezone": tz_name, "jobs_total": len(jobs)})

    runs = []
    for job in jobs:
        if not job["enabled"]:
            continue
        for t in occurrences(job, now, end, tz):
            runs.append((t, job["id"], job))
    runs.sort(key=lambda r: (r[0], r[1]))

    for t, job_id, job in runs:
        now_local = format_local(t.astimezone(tz))
        emit({
            "event": "JOB_ELIGIBLE",
            "job_id": job_id,
            "kind": job["kind"],
            "now_local": now_local,
        })
        run_job(job, args.mount, base_dirs, now_local, args.backup)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
