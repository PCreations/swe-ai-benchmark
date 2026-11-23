"""QA round 3 (checkpoint 6): backend transparency includes rendered body
equivalence.

"The choice of backend is invisible to HTTP clients": the note page served
for a submission by a local-backed process must equal the one served for the
same submission by an object-backed process.  Two different notes
necessarily differ only in what the specification makes per-note: the note's
short URL (``/n/{noteID}``, the only form in which the specification exposes
a note ID) and its creation timestamp (ISO 8601 UTC, ``...Z``).  The
comparison therefore normalises exactly those two things -- note URLs and
timestamps -- and nothing else; any other per-note text in the page (for
instance the bare note ID rendered as page text) makes the two backends'
pages differ.
"""
import re

import pytest

from test_storage_backends import (  # noqa: F401  (fixtures)
    TS_RE,
    fake_s3,
    object_spec,
    servers,
    slow_get,
    submit_ok,
)

NOTE_URL_RE = re.compile(r"/n/[A-Za-z0-9]+")


def normalise(text):
    text = NOTE_URL_RE.sub("/n/NOTEID", text)
    return TS_RE.sub("TIMESTAMP", text)


CASES = [
    ("Hello from the transparency check.\nSecond line <b>&amp;</b>", None),
    ("Some *markdown* body with `code`.\n\n- one\n- two\n", "markdown"),
]


@pytest.mark.parametrize("content,mode", CASES)
def test_note_page_identical_across_backends(tmp_path, fake_s3, servers, content, mode):
    s3 = fake_s3()
    (tmp_path / "loc").mkdir()
    (tmp_path / "obj").mkdir()
    local = servers(tmp_path / "loc", store="local:./data")
    obj = servers(tmp_path / "obj", store=object_spec(s3.url))

    lid = submit_ok(local, content, mode)
    oid = submit_ok(obj, content, mode)
    assert lid != oid

    lr = local.get(f"/n/{lid}")
    orr = slow_get(obj, f"/n/{oid}")
    assert lr.status == 200
    assert orr.status == 200, orr.body[:300]
    assert TS_RE.search(lr.text) and TS_RE.search(orr.text)
    assert normalise(lr.text) == normalise(orr.text)


def test_note_page_identical_across_two_local_stores(tmp_path, servers):
    # Same check between two local-backed processes: the only differences
    # allowed between two notes with the same source are URL and timestamp.
    content = "Same source, two notes."
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = servers(tmp_path / "a", store="local:./data")
    b = servers(tmp_path / "b", store="local:./data")
    aid = submit_ok(a, content)
    bid = submit_ok(b, content)
    assert aid != bid
    ra = a.get(f"/n/{aid}")
    rb = b.get(f"/n/{bid}")
    assert ra.status == 200 and rb.status == 200
    assert normalise(ra.text) == normalise(rb.text)
