"""QA round 1 (checkpoint 6): backend transparency includes rendered body
equivalence.

The specification requires the object backend to provide read-after-write
consistency for a note created and retrieved by the same running TextDrop
process, and the backend choice to be invisible to HTTP clients.  Real
S3-compatible providers (and QA's fake) may expose a freshly written object to
GET only after some replication lag.  These tests use a fake object store whose
newly PUT objects stay invisible to GET for the whole test, and check that the
note page served by the object-backed process is byte-for-byte the same as the
one served by a local-backed process for the same submission (modulo the
random note ID and the creation timestamp).
"""
import re

import pytest

from test_storage_backends import (  # noqa: F401  (fixtures)
    CONTAINER,
    TS_RE,
    FakeS3,
    fake_s3,
    object_spec,
    servers,
    slow_get,
    submit_ok,
)


class LaggingS3(FakeS3):
    """Fake S3 where objects written by PUT are not yet visible to GET/HEAD
    (simulated replication lag that outlasts the test)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.hidden = set()
        fake = self
        handler = self.httpd.RequestHandlerClass
        orig_put = handler.do_PUT
        orig_get = handler.do_GET
        orig_head = handler.do_HEAD

        def do_PUT(h):
            orig_put(h)
            path = h.path.split("?", 1)[0].lstrip("/")
            parts = path.split("/", 1)
            if len(parts) == 2 and parts[1]:
                with fake.lock:
                    fake.hidden.add((parts[0], parts[1]))

        def _is_hidden(h):
            path = h.path.split("?", 1)[0].lstrip("/")
            parts = path.split("/", 1)
            if len(parts) != 2 or not parts[1]:
                return False
            with fake.lock:
                return (parts[0], parts[1]) in fake.hidden

        def do_GET(h):
            if _is_hidden(h):
                h._record()
                return h._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
            return orig_get(h)

        def do_HEAD(h):
            if _is_hidden(h):
                h._record()
                return h._reply(404)
            return orig_head(h)

        handler.do_PUT = do_PUT
        handler.do_GET = do_GET
        handler.do_HEAD = do_HEAD


@pytest.fixture
def lagging_s3():
    fakes = []

    def _make(**kw):
        f = LaggingS3(**kw)
        fakes.append(f)
        return f

    yield _make
    for f in fakes:
        f.close()


def normalise(text, note_id):
    text = text.replace(note_id, "NOTEID")
    return TS_RE.sub("TIMESTAMP", text)


CASES = [
    ("Hello from the transparency check.\nSecond line <b>&amp;</b>", None),
    ("# Heading\n\nSome *markdown* body with `code`.\n\n- one\n- two\n", "markdown"),
]


@pytest.mark.parametrize("content,mode", CASES)
def test_object_page_equals_local_page_despite_replication_lag(
    tmp_path, lagging_s3, servers, content, mode
):
    s3 = lagging_s3()
    (tmp_path / "loc").mkdir()
    (tmp_path / "obj").mkdir()
    local = servers(tmp_path / "loc", store="local:./data")
    obj = servers(tmp_path / "obj", store=object_spec(s3.url))

    lid = submit_ok(local, content, mode)
    oid = submit_ok(obj, content, mode)
    assert s3.reqs("PUT"), "object backend did not write the note"

    lr = local.get(f"/n/{lid}")
    orr = slow_get(obj, f"/n/{oid}")
    assert lr.status == 200
    assert orr.status == 200, orr.body[:300]
    assert TS_RE.search(orr.text), "creation timestamp missing on object-backed page"
    assert normalise(orr.text, oid) == normalise(lr.text, lid)


def test_object_raw_text_read_after_write_despite_replication_lag(
    tmp_path, lagging_s3, servers
):
    s3 = lagging_s3()
    obj = servers(tmp_path, store=object_spec(s3.url))
    content = "raw text\nline two  \n"
    oid = submit_ok(obj, content)
    r = slow_get(obj, f"/n/{oid}/text")
    assert r.status == 200, r.body[:300]
    assert r.text == content
