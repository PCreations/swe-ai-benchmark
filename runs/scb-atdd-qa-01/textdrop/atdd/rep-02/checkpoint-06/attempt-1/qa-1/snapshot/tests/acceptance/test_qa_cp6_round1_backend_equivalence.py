"""QA round 1 (storage backends checkpoint): backend transparency includes
rendered body equivalence.

The rendered note page must be identical whichever backend serves it; the only
per-note variation allowed is the note ID and the creation time shown as
visible text. To keep the test deterministic the object-backend note is seeded
with a fixed creation time (so it always differs from the local note's "now"
timestamp) and both pages are normalised by replacing the note ID and the
visible (text-node) timestamp. Any other difference -- e.g. a timestamp that
leaks into markup attributes -- makes the bodies diverge.
"""

import re

import pytest

from test_storage_backends import (  # noqa: F401  (fixtures)
    TS_RE,
    create_note,
    objstore,
    started,
)

SEEDED_TS = "2001-02-03T04:05:06Z"
TAG_OR_TS_RE = re.compile(r"<[^>]*>|" + TS_RE.pattern)


def normalise(page, note_id):
    body = page.replace(note_id, "NOTEID")

    def sub(m):
        token = m.group(0)
        return token if token.startswith("<") else "TIMESTAMP"

    return TAG_OR_TS_RE.sub(sub, body)


@pytest.mark.parametrize(
    "content,mode",
    [
        ("plain equivalence <b>&amp;</b>\nsecond line", None),
        ("some *markdown* text\n\n- item one\n- item two", "markdown"),
    ],
    ids=["plain", "markdown"],
)
def test_rendered_body_identical_across_backends(started, objstore, tmp_path, content, mode):
    seeded_id = "Equiv0001"
    objstore.seed(seeded_id, {"content": content, "mode": mode or "",
                              "created_at": SEEDED_TS})
    obj = started(["--store", objstore.spec()])
    local = started(["--store", f"local:{tmp_path}"])

    local_id = create_note(local, content, mode)
    local_page = local.get(f"/n/{local_id}")
    obj_page = obj.get(f"/n/{seeded_id}")
    assert local_page.status == 200
    assert obj_page.status == 200
    assert SEEDED_TS in obj_page.text
    assert TS_RE.search(local_page.text)

    assert normalise(local_page.text, local_id) == normalise(obj_page.text, seeded_id)
