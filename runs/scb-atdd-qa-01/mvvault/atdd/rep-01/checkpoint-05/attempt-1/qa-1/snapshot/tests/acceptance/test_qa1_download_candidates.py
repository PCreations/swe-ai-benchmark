"""QA round 1: download candidate selection.

Spec: "Only entries without a corresponding media file in <vault>/media/ are
candidates" where a media file's "Filename contains entry id", and "Stale
partial-download artifacts must not block a later successful download".

QA observed that
- an entry whose media file already exists (named so that it contains the id,
  but not exactly ``<id>.<ext>``) was downloaded again, and
- an entry with only a stale partial-download artifact was never downloaded.
"""

from pathlib import Path

import pytest

from test_downloads import MediaServer, episodes, init_vault, media, sync  # noqa: F401


@pytest.mark.parametrize(
    "existing_name",
    [
        "already_ep.f137.mp4",
        "Some Title [already_ep].mp4",
        "already_ep - Some Title.mp4",
        "20240101_already_ep.webm",
    ],
)
def test_existing_media_file_containing_id_is_not_redownloaded(workdir, media, existing_name):
    init_vault(workdir, media)
    media.set(episodes=episodes("already_ep", "fresh_ep"))
    mdir = Path(workdir) / "vault" / "media"
    mdir.mkdir()
    (mdir / existing_name).write_bytes(b"local copy")
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert media.media_ids_requested() == ["fresh_ep"], media.requests
    assert (mdir / existing_name).read_bytes() == b"local copy"


def test_existing_media_file_counts_against_limit_selection(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("already_ep", "next_ep", "last_ep"))
    mdir = Path(workdir) / "vault" / "media"
    mdir.mkdir()
    (mdir / "already_ep.f137.mp4").write_bytes(b"local copy")
    r = sync(workdir, "--episodes=1")
    assert r.returncode == 0, r.stderr
    assert media.media_ids_requested() == ["next_ep"], media.requests


@pytest.mark.parametrize(
    "artifact_name",
    ["partial_ep.part", "partial_ep.tmp", "partial_ep.partial", "partial_ep.download"],
)
def test_stale_partial_artifact_does_not_block_download(workdir, media, artifact_name):
    init_vault(workdir, media)
    media.set(episodes=episodes("partial_ep"))
    mdir = Path(workdir) / "vault" / "media"
    mdir.mkdir()
    (mdir / artifact_name).write_bytes(b"PARTIAL")
    (mdir / "partial_ep.mp4.part").write_bytes(b"PARTIAL")
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert "/feed/media/partial_ep" in media.requests, media.requests
    expected = MediaServer.body("media", "partial_ep")
    complete = [p for p in mdir.iterdir() if p.is_file() and p.read_bytes() == expected]
    assert len(complete) == 1, sorted(p.name for p in mdir.iterdir())
    assert "partial_ep" in complete[0].name
    assert complete[0].suffix == ".mp4"
    # A later sync must not download it again.
    media.requests.clear()
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert media.media_requests() == [], media.requests
