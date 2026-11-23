"""QA round 2 (storage backends checkpoint): backend transparency includes
rendered body equivalence -- also when the object service is only eventually
consistent.

The spec requires that "the object backend must satisfy read-after-write
consistency for a note created and retrieved by the same running TextDrop
process". Real S3-compatible services (and generic self-hosted providers) may
briefly answer `GET` for a freshly written key with 404 (replication lag).
Under such a service, a note created through `POST /submit` and immediately
viewed through the same TextDrop process must still render exactly like the
same note on the local backend (modulo note ID and the creation timestamp),
not as a 404 page.

The fake object store below accepts PUTs but keeps newly written objects
invisible to GET (404 NoSuchKey) -- a deterministic stand-in for replication
lag. Pre-seeded objects remain visible.
"""

import pytest

from test_qa_cp6_round1_backend_equivalence import normalise
from test_storage_backends import (  # noqa: F401  (fixtures)
    CONTAINER,
    TS_RE,
    create_note,
    objstore,
    started,
)


class LaggingObjects(dict):
    """Objects written via PUT are stored but not yet readable via GET."""

    def __init__(self, initial):
        super().__init__(initial)
        self.pending = set()

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.pending.add(key)

    def get(self, key, default=None):
        if key in self.pending:
            return default
        return super().get(key, default)


@pytest.fixture
def lagging(objstore):
    objstore.objects = LaggingObjects(objstore.objects)
    return objstore


@pytest.mark.parametrize(
    "content,mode",
    [
        ("plain equivalence <b>&amp;</b>\nsecond line", None),
        ("some *markdown* text\n\n- item one\n- item two", "markdown"),
    ],
    ids=["plain", "markdown"],
)
def test_rendered_body_identical_with_lagging_object_store(
        started, lagging, tmp_path, content, mode):
    obj = started(["--store", lagging.spec()])
    local = started(["--store", f"local:{tmp_path}"])

    local_id = create_note(local, content, mode)
    obj_id = create_note(obj, content, mode)
    # The write really went to the object service...
    assert f"/{CONTAINER}/{obj_id}.json" in dict.keys(lagging.objects)

    local_page = local.get(f"/n/{local_id}")
    obj_page = obj.get(f"/n/{obj_id}")
    assert local_page.status == 200
    assert obj_page.status == 200, obj_page.text
    assert TS_RE.search(obj_page.text)
    assert normalise(local_page.text, local_id) == normalise(obj_page.text, obj_id)


def test_raw_text_read_after_write_with_lagging_object_store(started, lagging):
    obj = started(["--store", lagging.spec()])
    content = "raw read-after-write\nline two"
    nid = create_note(obj, content)
    raw = obj.get(f"/n/{nid}/text")
    assert raw.status == 200
    assert raw.body == content.encode("utf-8")
