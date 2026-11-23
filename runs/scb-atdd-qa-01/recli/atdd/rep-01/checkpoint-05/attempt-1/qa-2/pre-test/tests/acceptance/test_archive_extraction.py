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

UNSUPPORTED = "Error: Extraction only supported for '.zip' and '.tar.gz' file types."

FILES = {
    "alpha.txt": "alpha contents\n",
    "beta.txt": "beta contents\n",
    "sub/gamma.txt": "gamma contents\n",
}


def run(tmp_path, *args, cwd=None, env_extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    root_dir = tmp_path / "appctl-root"
    root_dir.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    env["APPCTL_ROOT_DIR"] = str(root_dir)
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(cwd or tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        stdin=subprocess.DEVNULL,
    )


def make_zip(path, files=FILES):
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in sorted(files.items()):
            zf.writestr(name, content)
    return path


def make_targz(path, files=FILES):
    with tarfile.open(path, "w:gz") as tf:
        for name, content in sorted(files.items()):
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 1700000000
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return path


def assert_extracted(dest, files=FILES):
    for name, content in files.items():
        p = dest / name
        assert p.is_file(), f"missing {name}; dest has {sorted(str(x.relative_to(dest)) for x in dest.rglob('*'))}"
        assert p.read_text() == content


@pytest.fixture(params=["zip", "tar.gz"])
def archive(request, tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    if request.param == "zip":
        return make_zip(src / "bundle.zip")
    return make_targz(src / "bundle.tar.gz")


# ---------- successful extraction ----------

def test_extract_into_explicit_path(tmp_path, archive):
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(tmp_path, "cli", "update", f"--archive={archive}", f"--path={dest}")
    assert r.returncode == 0, r.stderr
    assert_extracted(dest)


def test_extract_defaults_to_current_directory(tmp_path, archive):
    work = tmp_path / "work"
    work.mkdir()
    r = run(tmp_path, "cli", "update", f"--archive={archive}", cwd=work)
    assert r.returncode == 0, r.stderr
    assert_extracted(work)


def test_extract_overwrites_existing_writable_files(tmp_path, archive):
    dest = tmp_path / "dest"
    (dest / "sub").mkdir(parents=True)
    (dest / "alpha.txt").write_text("old alpha\n")
    (dest / "sub" / "gamma.txt").write_text("old gamma\n")
    (dest / "untouched.txt").write_text("keep me\n")
    r = run(tmp_path, "cli", "update", f"--archive={archive}", f"--path={dest}")
    assert r.returncode == 0, r.stderr
    assert_extracted(dest)
    assert (dest / "untouched.txt").read_text() == "keep me\n"
    assert "Warning: Unable to copy" not in r.stderr


def test_extract_is_repeatable(tmp_path, archive):
    dest = tmp_path / "dest"
    dest.mkdir()
    r1 = run(tmp_path, "cli", "update", f"--archive={archive}", f"--path={dest}")
    r2 = run(tmp_path, "cli", "update", f"--archive={archive}", f"--path={dest}")
    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, r2.stderr
    assert_extracted(dest)


def test_extract_succeeds_when_cache_dir_cannot_be_created(tmp_path, archive):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(tmp_path, "cli", "update", f"--archive={archive}", f"--path={dest}",
            env_extra={"APPCTL_CACHE_DIR": str(blocker / "cache")})
    assert r.returncode == 0, r.stderr
    assert_extracted(dest)
    assert "Error:" not in r.stderr


# ---------- non-writable files ----------

needs_non_root = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores file permissions"
)


@needs_non_root
def test_non_writable_file_warns_continues_and_errors(tmp_path, archive):
    dest = tmp_path / "dest"
    (dest / "sub").mkdir(parents=True)
    locked = dest / "beta.txt"
    locked.write_text("locked beta\n")
    locked.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        r = run(tmp_path, "cli", "update", f"--archive={archive}", f"--path={dest}")
    finally:
        locked.chmod(0o644)
    assert r.returncode != 0
    assert "Warning: Unable to copy 'beta.txt' to current directory." in r.stderr
    # Remaining files still extracted.
    assert (dest / "alpha.txt").read_text() == FILES["alpha.txt"]
    assert (dest / "sub" / "gamma.txt").read_text() == FILES["sub/gamma.txt"]
    assert locked.read_text() == "locked beta\n"
    # Error reported after the warning(s).
    lines = r.stderr.splitlines()
    warn_idx = next(i for i, l in enumerate(lines) if l.startswith("Warning: Unable to copy"))
    err_idx = [i for i, l in enumerate(lines) if l.startswith("Error:")]
    assert err_idx and err_idx[-1] > warn_idx
    assert r.stdout.count("Warning: Unable to copy") == 0


@needs_non_root
def test_non_writable_nested_files_warn_each_with_relative_path(tmp_path, archive):
    dest = tmp_path / "dest"
    (dest / "sub").mkdir(parents=True)
    locked = [dest / "alpha.txt", dest / "sub" / "gamma.txt"]
    for p in locked:
        p.write_text("locked\n")
        p.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        r = run(tmp_path, "cli", "update", f"--archive={archive}", f"--path={dest}")
    finally:
        for p in locked:
            p.chmod(0o644)
    assert r.returncode != 0
    assert "Warning: Unable to copy 'alpha.txt' to current directory." in r.stderr
    assert "Warning: Unable to copy 'sub/gamma.txt' to current directory." in r.stderr
    assert r.stderr.count("Warning: Unable to copy") == 2
    assert (dest / "beta.txt").read_text() == FILES["beta.txt"]


# ---------- unsupported formats / validation ----------

@pytest.mark.parametrize("name", ["bundle.tar.bz2", "bundle.rar", "bundle.tar", "bundle.gz", "bundle.txt"])
def test_unsupported_extension(tmp_path, name):
    src = tmp_path / "src"
    src.mkdir()
    archive = src / name
    # Real zip data with a wrong extension must still be rejected.
    make_zip(archive)
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(tmp_path, "cli", "update", f"--archive={archive}", f"--path={dest}")
    assert r.returncode == 1
    assert r.stderr.strip().splitlines()[-1] == UNSUPPORTED
    assert UNSUPPORTED not in r.stdout
    assert list(dest.iterdir()) == []


def test_missing_archive_file_errors_without_extracting(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(tmp_path, "cli", "update", f"--archive={tmp_path / 'nope.zip'}", f"--path={dest}")
    assert r.returncode == 1
    assert "Error:" in r.stderr
    assert "not a registered subcommand" not in r.stderr
    assert list(dest.iterdir()) == []


def test_corrupt_targz_warns_on_stderr(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    bad = src / "broken.tar.gz"
    bad.write_bytes(b"this is not a gzip stream at all")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run(tmp_path, "cli", "update", f"--archive={bad}", f"--path={dest}")
    assert r.returncode != 0
    assert "Warning:" in r.stderr
    assert "Traceback" not in r.stderr


def test_update_listed_in_cli_help(tmp_path):
    r = run(tmp_path, "cli")
    assert r.returncode == 0
    assert any(line.split()[:1] == ["update"] for line in r.stdout.splitlines())
