"""QA round 2: release archives must reproduce the package contents at the
extraction root, so that extracting the archives of profiles with colliding
(similar-looking) names into separate directories yields each package's own
files directly, without a wrapper directory."""
from pathlib import Path

from test_build import all_files, build_ok, extract, installer, pkg_dir
from test_qa_build_round1 import COLLIDING_PROFILES, _collision_tree


def _dest_name(profile):
    return profile.replace(" ", "-").replace("_", "-").replace("/", "-")


def test_build_profile_name_collisions_archives_extract_to_package_contents(env, tmp_path):
    root, home = env
    _collision_tree(root)
    out = tmp_path / "out"
    data = build_ok(root, home, "--os", "linux", "--output", out, "--release")
    entries = data["packages"]
    assert [e["profile"] for e in entries] == sorted(COLLIDING_PROFILES)

    for i, entry in enumerate(entries):
        mod = COLLIDING_PROFILES[entry["profile"]]
        pkg = pkg_dir(entry)
        dest = tmp_path / ("extract-%d" % i) / _dest_name(entry["profile"])
        extract(Path(entry["archive"]), dest)
        # Extraction reproduces the package contents at the extraction root.
        assert all_files(dest) == all_files(pkg), entry
        assert (dest / mod / ("%s.txt" % mod)).read_text() == "content of %s\n" % mod
        assert installer(dest).name == installer(pkg).name


def test_build_release_archive_extracts_without_wrapper_directory(env, tmp_path):
    root, home = env
    _collision_tree(root)
    out = tmp_path / "out"
    data = build_ok(root, home, "--os", "linux", "--profile", "alpha-release",
                    "--output", out, "--release")
    entry = data["packages"][0]
    dest = tmp_path / "alpha-release"
    extract(Path(entry["archive"]), dest)
    assert (dest / "delta" / "delta.txt").read_text() == "content of delta\n"
    installer(dest)
