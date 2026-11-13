"""Acceptance tests: archive extraction via `appctl cli update --archive=<path> [--path=<dest>]`.

Assumptions:
  - Without --path, files are extracted into the current working directory.
  - Relative paths in warnings are relative to the archive root (e.g. 'sub/b.txt').
"""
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

FILES = {
    "a.txt": "alpha\n",
    "sub/b.txt": "bravo\n",
    "sub/deep/c.txt": "charlie\n",
}

UNSUPPORTED_MSG = "Error: Extraction only supported for '.zip' and '.tar.gz' file types."

IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "approot"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    e = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    e["APPCTL_ROOT_DIR"] = str(root)
    e["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    e["HOME"] = str(home)
    return e


def run(env, *args, cwd):
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )


def make_zip(path, files=FILES):
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def make_targz(path, files=FILES):
    with tarfile.open(path, "w:gz") as tf:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            info.mtime = 0
            tf.addfile(info, io.BytesIO(data))
    return path


def assert_extracted(dest, files=FILES):
    for name, content in files.items():
        p = Path(dest) / name
        assert p.is_file(), f"missing {name}"
        assert p.read_text() == content


@pytest.mark.parametrize("maker,ext", [(make_zip, ".zip"), (make_targz, ".tar.gz")])
def test_extract_to_destination(tmp_path, env, maker, ext):
    archive = maker(tmp_path / f"pkg{ext}")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(env, "cli", "update", f"--archive={archive}", f"--path={dest}", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert_extracted(dest)
    assert "Error" not in r.stderr


@pytest.mark.parametrize("maker,ext", [(make_zip, ".zip"), (make_targz, ".tar.gz")])
def test_extract_defaults_to_current_directory(tmp_path, env, maker, ext):
    archive = maker(tmp_path / f"pkg{ext}")
    cwd = tmp_path / "work"
    cwd.mkdir()
    r = run(env, "cli", "update", f"--archive={archive}", cwd=cwd)
    assert r.returncode == 0, r.stderr
    assert_extracted(cwd)


@pytest.mark.parametrize("maker,ext", [(make_zip, ".zip"), (make_targz, ".tar.gz")])
def test_existing_writable_files_overwritten(tmp_path, env, maker, ext):
    archive = maker(tmp_path / f"pkg{ext}")
    dest = tmp_path / "dest"
    (dest / "sub").mkdir(parents=True)
    (dest / "a.txt").write_text("old a\n")
    (dest / "sub" / "b.txt").write_text("old b\n")
    (dest / "keep.txt").write_text("untouched\n")
    r = run(env, "cli", "update", f"--archive={archive}", f"--path={dest}", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert_extracted(dest)
    assert (dest / "keep.txt").read_text() == "untouched\n"
    assert "Warning: Unable to copy" not in r.stderr


@pytest.mark.skipif(IS_ROOT, reason="root can write read-only files")
@pytest.mark.parametrize("maker,ext", [(make_zip, ".zip"), (make_targz, ".tar.gz")])
def test_non_writable_files_warn_and_error_after_completion(tmp_path, env, maker, ext):
    archive = maker(tmp_path / f"pkg{ext}")
    dest = tmp_path / "dest"
    (dest / "sub").mkdir(parents=True)
    ro1 = dest / "a.txt"
    ro2 = dest / "sub" / "b.txt"
    ro1.write_text("locked a\n")
    ro2.write_text("locked b\n")
    ro1.chmod(stat.S_IRUSR)
    ro2.chmod(stat.S_IRUSR)
    try:
        r = run(env, "cli", "update", f"--archive={archive}", f"--path={dest}", cwd=tmp_path)
    finally:
        ro1.chmod(stat.S_IRUSR | stat.S_IWUSR)
        ro2.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert r.returncode != 0
    assert "Warning: Unable to copy 'a.txt' to current directory." in r.stderr
    assert "Warning: Unable to copy 'sub/b.txt' to current directory." in r.stderr
    assert r.stderr.count("Warning: Unable to copy") == 2
    # warnings come before the final error
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    err_idx = [i for i, l in enumerate(lines) if l.startswith("Error:")]
    warn_idx = [i for i, l in enumerate(lines) if l.startswith("Warning: Unable to copy")]
    assert err_idx, r.stderr
    assert max(warn_idx) < err_idx[-1]
    # non-writable files untouched, remaining files extracted
    assert ro1.read_text() == "locked a\n"
    assert ro2.read_text() == "locked b\n"
    assert (dest / "sub" / "deep" / "c.txt").read_text() == "charlie\n"
    assert r.stdout.count("Success") == 0


@pytest.mark.parametrize("name", ["pkg.rar", "pkg.tar", "pkg.tgz", "pkg.7z", "pkg.gz"])
def test_unsupported_format(tmp_path, env, name):
    archive = tmp_path / name
    archive.write_bytes(b"not really an archive")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(env, "cli", "update", f"--archive={archive}", f"--path={dest}", cwd=tmp_path)
    assert r.returncode == 1
    assert UNSUPPORTED_MSG in r.stderr
    assert UNSUPPORTED_MSG not in r.stdout
    assert list(dest.iterdir()) == []


def test_unsupported_format_with_zip_content(tmp_path, env):
    # extension decides, not content
    archive = make_zip(tmp_path / "pkg.bin")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(env, "cli", "update", f"--archive={archive}", f"--path={dest}", cwd=tmp_path)
    assert r.returncode == 1
    assert UNSUPPORTED_MSG in r.stderr
    assert list(dest.iterdir()) == []


def test_missing_archive_file_is_error(tmp_path, env):
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(env, "cli", "update", f"--archive={tmp_path / 'nope.zip'}", f"--path={dest}",
            cwd=tmp_path)
    assert r.returncode == 1
    assert "Error:" in r.stderr
    assert list(dest.iterdir()) == []


def test_corrupt_targz_warns(tmp_path, env):
    archive = tmp_path / "broken.tar.gz"
    archive.write_bytes(b"this is not gzip data at all")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(env, "cli", "update", f"--archive={archive}", f"--path={dest}", cwd=tmp_path)
    assert r.returncode != 0
    assert "Warning:" in r.stderr


def test_cli_help_lists_update(tmp_path, env):
    r = run(env, "help", "cli", cwd=tmp_path)
    assert r.returncode == 0
    assert any(l.split()[:1] == ["update"] for l in r.stdout.splitlines()), r.stdout
