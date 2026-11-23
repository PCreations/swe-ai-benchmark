"""QA round 1: entries that already have a media file are not download candidates.

Spec: "Only entries without a corresponding media file in <vault>/media/ are
candidates" and the media filename rule is "Filename contains entry id". So an
existing media file whose name *contains* the entry id (not necessarily equal
to `<id>.<ext>`) must prevent re-downloading that entry's media.
"""

import pytest

from test_cli_download import (  # noqa: F401  (fixtures re-exported)
    assert_downloaded,
    media_requested,
    run,
    srv,
    vault,
)
from conftest import make_entry


EXISTING_NAMES = [
    "already_ep.media.mp4",             # multi-dot name
    "already_ep_video.mp4",             # id as prefix
    "2024-01-01_already_ep.mp4",        # id as suffix of stem
    "Title already_ep [already_ep].webm",
]


@pytest.mark.parametrize("existing", EXISTING_NAMES)
def test_skip_downloaded_candidate(tmp_path, vault, srv, existing):
    srv.set_payload(
        episodes=[
            make_entry("already_ep", published="2024-03-01T10:00:00"),
            make_entry("fresh_one", published="2024-02-01T10:00:00"),
        ]
    )
    srv.add_all("already_ep", "fresh_one")
    media = vault / "media"
    media.mkdir()
    (media / existing).write_bytes(b"EXISTING")

    r = run(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert media_requested(srv, "already_ep") == [], srv.get_paths("/chan/media/")
    assert (media / existing).read_bytes() == b"EXISTING"
    assert_downloaded(vault, "fresh_one")


@pytest.mark.parametrize("existing", EXISTING_NAMES)
def test_skip_downloaded_candidate_does_not_consume_limit(tmp_path, vault, srv, existing):
    srv.set_payload(
        episodes=[
            make_entry("already_ep", published="2024-03-01T10:00:00"),
            make_entry("fresh_one", published="2024-02-01T10:00:00"),
        ]
    )
    srv.add_all("already_ep", "fresh_one")
    media = vault / "media"
    media.mkdir()
    (media / existing).write_bytes(b"EXISTING")

    r = run(tmp_path, "sync", "v", "--episodes=1")
    assert r.returncode == 0, r.stderr
    assert media_requested(srv, "already_ep") == []
    assert_downloaded(vault, "fresh_one")
