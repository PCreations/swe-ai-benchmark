"""Archive extraction (.zip / .tar.gz) for appctl."""

import os
import shutil
import tarfile
import tempfile

from appctl_output import OUT, OutputError
from appctl_process import proc_run

UNSUPPORTED = ("Error: Extraction only supported for '.zip' and '.tar.gz' "
               "file types.")


def archive_type(path):
    low = str(path).lower()
    if low.endswith(".zip"):
        return "zip"
    if low.endswith(".tar.gz"):
        return "tar.gz"
    return None


def validate_archive(path):
    kind = archive_type(path)
    if kind is None:
        raise OutputError(UNSUPPORTED)
    if not os.path.isfile(path):
        raise OutputError("Error: Archive '%s' not found." % path)
    return kind


def _safe_members_zip(zf, dest):
    root = os.path.realpath(dest)
    for info in zf.infolist():
        target = os.path.realpath(os.path.join(dest, info.filename))
        if target != root and not target.startswith(root + os.sep):
            raise OutputError("Error: Archive member '%s' escapes the "
                              "extraction directory." % info.filename)


def _extract_zip(archive, dest):
    try:
        import zlib  # noqa: F401  (deflate support)
        import zipfile
    except ImportError:
        raise OutputError("Error: Extracting a zip file requires the zip "
                          "extension (zlib/zipfile) to be available.")
    try:
        with zipfile.ZipFile(archive) as zf:
            _safe_members_zip(zf, dest)
            zf.extractall(dest)
    except (zipfile.BadZipFile, OSError) as e:
        raise OutputError("Error: Failed to extract '%s': %s" % (archive, e))


def _extract_targz(archive, dest):
    try:
        with tarfile.open(archive, "r:gz") as tf:
            try:
                tf.extractall(dest, filter="data")
            except TypeError:
                tf.extractall(dest)
        return
    except (tarfile.TarError, OSError, EOFError) as e:
        OUT.warning("Failed to extract '%s' with the tarfile module (%s). "
                    "Retrying with the system 'tar' command." % (archive, e))
    shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(dest, exist_ok=True)
    res = proc_run(["tar", "-xzf", archive, "-C", dest])
    if res.return_code != 0:
        raise OutputError("Error: Failed to extract '%s': %s"
                          % (archive, res.stderr.strip()))


def _copy_tree(src, dest):
    """Copy extracted files over dest; return list of relative failures."""
    failed = []
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, src)
        target_dir = dest if rel_dir == "." else os.path.join(dest, rel_dir)
        if not os.path.isdir(target_dir):
            try:
                os.makedirs(target_dir)
            except OSError:
                pass
        for name in sorted(filenames):
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            rel = rel.replace(os.sep, "/")
            s = os.path.join(dirpath, name)
            d = os.path.join(target_dir, name)
            if os.path.lexists(d) and not os.access(d, os.W_OK):
                failed.append(rel)
                OUT.warning("Unable to copy '%s' to current directory." % rel)
                continue
            try:
                shutil.copyfile(s, d)
                shutil.copymode(s, d)
            except OSError:
                failed.append(rel)
                OUT.warning("Unable to copy '%s' to current directory." % rel)
    return failed


def extract(archive, dest):
    kind = validate_archive(archive)
    archive = os.path.abspath(archive)
    dest = os.path.abspath(dest)
    if not os.path.isdir(dest):
        try:
            os.makedirs(dest)
        except OSError as e:
            raise OutputError("Error: Failed to create directory '%s': %s."
                              % (dest, e.strerror or e))
    tmp = tempfile.mkdtemp(prefix="appctl-extract-")
    try:
        if kind == "zip":
            _extract_zip(archive, tmp)
        else:
            _extract_targz(archive, tmp)
        failed = _copy_tree(tmp, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failed:
        raise OutputError("Error: There was an error overwriting existing "
                          "files.")
    return True
