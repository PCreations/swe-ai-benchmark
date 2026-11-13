import io
import os
import stat
import tarfile
import zipfile

import pytest

UNSUPPORTED = ("Error: Extraction only supported for '.zip' and "
               "'.tar.gz' file types.")

FILES = {
    "a.txt": "alpha\n",
    "b.txt": "bravo\n",
    "sub/c.txt": "charlie\n",
}


def make_zip(path, files=FILES):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in sorted(files.items()):
            zf.writestr(name, data)
    return path


def make_targz(path, files=FILES):
    with tarfile.open(path, "w:gz") as tf:
        for name, data in sorted(files.items()):
            raw = data.encode()
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            info.mtime = 0
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(raw))
    return path


def assert_extracted(dest, files=FILES):
    for name, data in files.items():
        p = dest / name
        assert p.is_file(), "missing %s" % name
        assert p.read_text() == data


def _env(tmp_path):
    return {"APPCTL_CACHE_DIR": str(tmp_path / "cache")}


# ---------- unsupported formats ----------

@pytest.mark.parametrize("name", ["pkg.rar", "pkg.tar", "pkg.7z", "pkg.txt"])
def test_unsupported_extension_errors(run, tmp_path, name):
    archive = tmp_path / name
    archive.write_bytes(b"not really an archive")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run("cli", "update", "--archive=%s" % archive, "--path=%s" % dest,
            env_extra=_env(tmp_path))
    assert r.returncode == 1
    assert UNSUPPORTED in r.stderr
    assert UNSUPPORTED not in r.stdout
    assert list(dest.iterdir()) == []


def test_unsupported_extension_validated_before_extraction(run, tmp_path):
    # A real zip archive with a wrong extension must not be extracted.
    archive = make_zip(tmp_path / "pkg.bin")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run("cli", "update", "--archive=%s" % archive, "--path=%s" % dest,
            env_extra=_env(tmp_path))
    assert r.returncode == 1
    assert UNSUPPORTED in r.stderr
    assert list(dest.iterdir()) == []


# ---------- successful extraction ----------

def test_zip_extracts_into_destination(run, tmp_path):
    archive = make_zip(tmp_path / "pkg.zip")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run("cli", "update", "--archive=%s" % archive, "--path=%s" % dest,
            env_extra=_env(tmp_path))
    assert r.returncode == 0, r.stderr
    assert_extracted(dest)
    assert "Error" not in r.stderr


def test_targz_extracts_into_destination(run, tmp_path):
    archive = make_targz(tmp_path / "pkg.tar.gz")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run("cli", "update", "--archive=%s" % archive, "--path=%s" % dest,
            env_extra=_env(tmp_path))
    assert r.returncode == 0, r.stderr
    assert_extracted(dest)
    assert "Error" not in r.stderr


def test_default_destination_is_current_directory(run, tmp_path):
    archive = make_zip(tmp_path / "pkg.zip")
    work = tmp_path / "work"
    work.mkdir()
    r = run("cli", "update", "--archive=%s" % archive, cwd=work,
            env_extra=_env(tmp_path))
    assert r.returncode == 0, r.stderr
    assert_extracted(work)


@pytest.mark.parametrize("maker,name", [(make_zip, "pkg.zip"),
                                        (make_targz, "pkg.tar.gz")])
def test_existing_writable_files_overwritten(run, tmp_path, maker, name):
    archive = maker(tmp_path / name)
    dest = tmp_path / "dest"
    (dest / "sub").mkdir(parents=True)
    (dest / "a.txt").write_text("old a\n")
    (dest / "sub" / "c.txt").write_text("old c\n")
    (dest / "keep.txt").write_text("untouched\n")
    r = run("cli", "update", "--archive=%s" % archive, "--path=%s" % dest,
            env_extra=_env(tmp_path))
    assert r.returncode == 0, r.stderr
    assert_extracted(dest)
    assert (dest / "keep.txt").read_text() == "untouched\n"


def test_extraction_is_repeatable(run, tmp_path):
    archive = make_targz(tmp_path / "pkg.tar.gz")
    dest = tmp_path / "dest"
    dest.mkdir()
    args = ("cli", "update", "--archive=%s" % archive, "--path=%s" % dest)
    r1 = run(*args, env_extra=_env(tmp_path))
    r2 = run(*args, env_extra=_env(tmp_path))
    assert r1.returncode == 0 and r2.returncode == 0, r1.stderr + r2.stderr
    assert_extracted(dest)


# ---------- non-writable files ----------

def _is_root():
    return hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.mark.skipif(_is_root(), reason="root can write read-only files")
@pytest.mark.parametrize("maker,name", [(make_zip, "pkg.zip"),
                                        (make_targz, "pkg.tar.gz")])
def test_non_writable_file_warns_and_continues_then_errors(run, tmp_path,
                                                           maker, name):
    archive = maker(tmp_path / name)
    dest = tmp_path / "dest"
    dest.mkdir()
    locked = dest / "a.txt"
    locked.write_text("locked\n")
    locked.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        r = run("cli", "update", "--archive=%s" % archive,
                "--path=%s" % dest, env_extra=_env(tmp_path))
    finally:
        locked.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert ("Warning: Unable to copy 'a.txt' to current directory."
            in r.stderr), r.stderr
    assert r.returncode != 0
    assert "Error" in r.stderr
    # extraction continued for the remaining files
    assert locked.read_text() == "locked\n"
    assert (dest / "b.txt").read_text() == "bravo\n"
    assert (dest / "sub" / "c.txt").read_text() == "charlie\n"


@pytest.mark.skipif(_is_root(), reason="root can write read-only files")
def test_multiple_non_writable_files_warn_each(run, tmp_path):
    archive = make_zip(tmp_path / "pkg.zip")
    dest = tmp_path / "dest"
    dest.mkdir()
    locked = [dest / "a.txt", dest / "b.txt"]
    for p in locked:
        p.write_text("locked\n")
        p.chmod(stat.S_IRUSR)
    try:
        r = run("cli", "update", "--archive=%s" % archive,
                "--path=%s" % dest, env_extra=_env(tmp_path))
    finally:
        for p in locked:
            p.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert "Warning: Unable to copy 'a.txt' to current directory." in r.stderr
    assert "Warning: Unable to copy 'b.txt' to current directory." in r.stderr
    assert r.returncode != 0
    assert (dest / "sub" / "c.txt").read_text() == "charlie\n"


# ---------- cache directory resilience ----------

def test_uncreatable_cache_dir_does_not_halt_extraction(run, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("i am a file")
    archive = make_zip(tmp_path / "pkg.zip")
    dest = tmp_path / "dest"
    dest.mkdir()
    r = run("cli", "update", "--archive=%s" % archive, "--path=%s" % dest,
            env_extra={"APPCTL_CACHE_DIR": str(blocker / "cache")})
    assert r.returncode == 0, r.stderr
    assert_extracted(dest)
    assert not (blocker / "cache").exists()
