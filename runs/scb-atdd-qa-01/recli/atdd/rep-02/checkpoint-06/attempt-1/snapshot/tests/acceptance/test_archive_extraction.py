"""Acceptance tests: archive extraction via `appctl cli update --archive`."""
import io
import os
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

UNSUPPORTED = ("Error: Extraction only supported for '.zip' and '.tar.gz' "
               "file types.")

# Several top-level entries so that the expected layout does not depend on
# whether a single wrapping directory would be stripped.
FILES = {
    "readme.txt": b"hello readme\n",
    "lib/core.py": b"print('core')\n",
    "lib/sub/deep.txt": b"deep content\n",
}


def _env(tmp_path, extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    env["APPCTL_ROOT_DIR"] = str(tmp_path / "approot")
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    if extra:
        env.update(extra)
    return env


def _run(tmp_path, *args, cwd=None, extra=None):
    return subprocess.run(
        [sys.executable, str(APP), *args],
        capture_output=True, text=True, timeout=30,
        cwd=str(cwd or ROOT), env=_env(tmp_path, extra),
        stdin=subprocess.DEVNULL,
    )


def make_zip(path, files=FILES):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    return path


def make_targz(path, files=FILES):
    with tarfile.open(path, "w:gz") as tf:
        dirs = set()
        for name in files:
            parts = name.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                dirs.add("/".join(parts[:i]))
        for d in sorted(dirs):
            ti = tarfile.TarInfo(d)
            ti.type = tarfile.DIRTYPE
            ti.mode = 0o755
            ti.mtime = 1577836800
            tf.addfile(ti)
        for name, data in sorted(files.items()):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = 0o644
            ti.mtime = 1577836800
            tf.addfile(ti, io.BytesIO(data))
    return path


def assert_tree(dest, files=FILES):
    for name, data in files.items():
        p = dest / name
        assert p.is_file(), "missing %s" % name
        assert p.read_bytes() == data


def _skip_if_root():
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("permission checks are ineffective as root")


# --------------------------------------------------------------------------
# Successful extraction
# --------------------------------------------------------------------------

def test_zip_extracts_into_destination(tmp_path):
    archive = make_zip(tmp_path / "pkg.zip")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = _run(tmp_path, "cli", "update", "--archive=%s" % archive,
             "--path=%s" % dest)
    assert r.returncode == 0, r.stderr
    assert "Error:" not in r.stderr
    assert_tree(dest)


def test_targz_extracts_into_destination(tmp_path):
    archive = make_targz(tmp_path / "pkg.tar.gz")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = _run(tmp_path, "cli", "update", "--archive=%s" % archive,
             "--path=%s" % dest)
    assert r.returncode == 0, r.stderr
    assert "Error:" not in r.stderr
    assert_tree(dest)


def test_zip_and_targz_produce_same_tree(tmp_path):
    z = make_zip(tmp_path / "a.zip")
    t = make_targz(tmp_path / "b.tar.gz")
    d1, d2 = tmp_path / "d1", tmp_path / "d2"
    d1.mkdir()
    d2.mkdir()
    r1 = _run(tmp_path, "cli", "update", "--archive=%s" % z, "--path=%s" % d1)
    r2 = _run(tmp_path, "cli", "update", "--archive=%s" % t, "--path=%s" % d2)
    assert r1.returncode == 0 and r2.returncode == 0, r1.stderr + r2.stderr

    def listing(d):
        return sorted(str(p.relative_to(d)) for p in d.rglob("*")
                      if p.is_file())
    assert listing(d1) == listing(d2) == sorted(FILES)


def test_extraction_defaults_to_current_directory(tmp_path):
    archive = make_zip(tmp_path / "pkg.zip")
    work = tmp_path / "work"
    work.mkdir()
    r = _run(tmp_path, "cli", "update", "--archive=%s" % archive, cwd=work)
    assert r.returncode == 0, r.stderr
    assert_tree(work)


def test_existing_writable_files_are_overwritten(tmp_path):
    archive = make_zip(tmp_path / "pkg.zip")
    dest = tmp_path / "dest"
    (dest / "lib").mkdir(parents=True)
    (dest / "readme.txt").write_bytes(b"OLD\n")
    (dest / "lib" / "core.py").write_bytes(b"OLD CORE\n")
    (dest / "keep.txt").write_bytes(b"untouched\n")
    r = _run(tmp_path, "cli", "update", "--archive=%s" % archive,
             "--path=%s" % dest)
    assert r.returncode == 0, r.stderr
    assert "Unable to copy" not in r.stderr
    assert_tree(dest)
    # Files not in the archive are left alone.
    assert (dest / "keep.txt").read_bytes() == b"untouched\n"


def test_targz_overwrites_existing_writable_files(tmp_path):
    archive = make_targz(tmp_path / "pkg.tar.gz")
    dest = tmp_path / "dest"
    (dest / "lib" / "sub").mkdir(parents=True)
    (dest / "lib" / "sub" / "deep.txt").write_bytes(b"OLD\n")
    r = _run(tmp_path, "cli", "update", "--archive=%s" % archive,
             "--path=%s" % dest)
    assert r.returncode == 0, r.stderr
    assert_tree(dest)


def test_extraction_is_repeatable(tmp_path):
    archive = make_zip(tmp_path / "pkg.zip")
    dest = tmp_path / "dest"
    dest.mkdir()
    for _ in range(2):
        r = _run(tmp_path, "cli", "update", "--archive=%s" % archive,
                 "--path=%s" % dest)
        assert r.returncode == 0, r.stderr
    assert_tree(dest)


# --------------------------------------------------------------------------
# Non-writable files
# --------------------------------------------------------------------------

def _make_readonly(path):
    os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)


def _restore(path):
    os.chmod(path, 0o644)


@pytest.mark.parametrize("maker,name", [(make_zip, "pkg.zip"),
                                        (make_targz, "pkg.tar.gz")])
def test_non_writable_file_warns_continues_then_errors(tmp_path, maker, name):
    _skip_if_root()
    archive = maker(tmp_path / name)
    dest = tmp_path / "dest"
    (dest / "lib").mkdir(parents=True)
    ro = dest / "lib" / "core.py"
    ro.write_bytes(b"READONLY\n")
    _make_readonly(ro)
    try:
        r = _run(tmp_path, "cli", "update", "--archive=%s" % archive,
                 "--path=%s" % dest)
    finally:
        _restore(ro)
    assert r.returncode == 1, (r.stdout, r.stderr)
    lines = r.stderr.splitlines()
    warn = "Warning: Unable to copy 'lib/core.py' to current directory."
    assert lines.count(warn) == 1, r.stderr
    assert any(l.startswith("Error:") for l in lines), r.stderr
    # The warning comes before the final error.
    first_err = next(i for i, l in enumerate(lines) if l.startswith("Error:"))
    assert lines.index(warn) < first_err
    # The read-only file was not overwritten...
    assert ro.read_bytes() == b"READONLY\n"
    # ...but the remaining files were extracted.
    assert (dest / "readme.txt").read_bytes() == FILES["readme.txt"]
    assert (dest / "lib" / "sub" / "deep.txt").read_bytes() == \
        FILES["lib/sub/deep.txt"]


def test_one_warning_per_non_writable_file(tmp_path):
    _skip_if_root()
    archive = make_zip(tmp_path / "pkg.zip")
    dest = tmp_path / "dest"
    (dest / "lib" / "sub").mkdir(parents=True)
    ro1 = dest / "readme.txt"
    ro2 = dest / "lib" / "sub" / "deep.txt"
    for p in (ro1, ro2):
        p.write_bytes(b"RO\n")
        _make_readonly(p)
    try:
        r = _run(tmp_path, "cli", "update", "--archive=%s" % archive,
                 "--path=%s" % dest)
    finally:
        for p in (ro1, ro2):
            _restore(p)
    assert r.returncode == 1, r.stderr
    warns = sorted(l for l in r.stderr.splitlines()
                   if l.startswith("Warning: Unable to copy"))
    assert warns == [
        "Warning: Unable to copy 'lib/sub/deep.txt' to current directory.",
        "Warning: Unable to copy 'readme.txt' to current directory.",
    ]
    assert (dest / "lib" / "core.py").read_bytes() == FILES["lib/core.py"]
    assert ro1.read_bytes() == b"RO\n"
    assert ro2.read_bytes() == b"RO\n"


# --------------------------------------------------------------------------
# Unsupported formats / validation
# --------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["pkg.rar", "pkg.tar", "pkg.gz", "pkg.txt",
                                  "pkg.tgz", "pkg.tar.bz2"])
def test_unsupported_extension_errors(tmp_path, name):
    archive = tmp_path / name
    archive.write_bytes(b"not really an archive")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = _run(tmp_path, "cli", "update", "--archive=%s" % archive,
             "--path=%s" % dest)
    assert r.returncode == 1
    assert UNSUPPORTED in r.stderr.splitlines(), r.stderr
    assert r.stdout == ""
    assert list(dest.iterdir()) == []


def test_unsupported_extension_with_valid_zip_content(tmp_path):
    archive = make_zip(tmp_path / "pkg.zip")
    renamed = tmp_path / "pkg.7z"
    archive.rename(renamed)
    dest = tmp_path / "dest"
    dest.mkdir()
    r = _run(tmp_path, "cli", "update", "--archive=%s" % renamed,
             "--path=%s" % dest)
    assert r.returncode == 1
    assert UNSUPPORTED in r.stderr.splitlines(), r.stderr
    assert list(dest.iterdir()) == []


def test_missing_archive_file_errors_without_extraction(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    r = _run(tmp_path, "cli", "update",
             "--archive=%s" % (tmp_path / "nope.zip"), "--path=%s" % dest)
    assert r.returncode == 1
    assert "Error:" in r.stderr
    assert "not a registered subcommand" not in r.stderr
    assert "unknown --archive parameter" not in r.stderr
    assert list(dest.iterdir()) == []


def test_cli_update_listed_in_cli_help(tmp_path):
    r = _run(tmp_path, "help", "cli")
    assert r.returncode == 0, r.stderr
    assert any(l.split()[:1] == ["update"] for l in r.stdout.splitlines()), \
        r.stdout


# --------------------------------------------------------------------------
# Cache directory creation failure is non-halting
# --------------------------------------------------------------------------

def test_uncreatable_cache_dir_does_not_halt_extraction(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("i am a file")
    bad_cache = blocker / "cache"
    archive = make_zip(tmp_path / "pkg.zip")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = _run(tmp_path, "cli", "update", "--archive=%s" % archive,
             "--path=%s" % dest, extra={"APPCTL_CACHE_DIR": str(bad_cache)})
    assert r.returncode == 0, r.stderr
    assert_tree(dest)
    for line in r.stderr.splitlines():
        if "Failed to create directory" in line:
            assert line.startswith(
                "Warning: Failed to create directory '%s': " % bad_cache)
            assert line.endswith(".")
