"""QA round 2 (checkpoint 6): backend transparency includes rendered body
equivalence.

S3-compatible providers (AWS S3, GCS interoperability mode, self-hosted
services) answer a GET for an object that was *just* written with transient
server-side errors such as ``503 SlowDown`` or ``500 InternalError`` while
the write propagates; S3 clients retry those.  The specification requires
read-after-write consistency for a note created and retrieved by the same
running TextDrop process and the backend to be invisible to HTTP clients, so
the note page served by an object-backed process must equal the one served by
a local-backed process for the same submission (modulo the random note ID and
the creation timestamp), even when the provider's first GET of the new object
fails transiently.

A persistent retrieval error still maps to HTTP 500 (see
test_storage_backends.test_object_read_failure_returns_500); here the error
happens only once per freshly written object.
"""
import pytest

from test_storage_backends import (  # noqa: F401  (fixtures)
    TS_RE,
    FakeS3,
    object_spec,
    servers,
    slow_get,
    submit_ok,
)


class TransientS3(FakeS3):
    """Fake S3 whose first GET of each object written by PUT fails once with
    a transient server error; later GETs succeed."""

    def __init__(self, transient_status=503, failures=1, **kw):
        super().__init__(**kw)
        self.pending = {}
        fake = self
        handler = self.httpd.RequestHandlerClass
        orig_put = handler.do_PUT
        orig_get = handler.do_GET

        def _key(h):
            path = h.path.split("?", 1)[0].lstrip("/")
            parts = path.split("/", 1)
            if len(parts) == 2 and parts[1]:
                return (parts[0], parts[1])
            return None

        def do_PUT(h):
            orig_put(h)
            key = _key(h)
            if key is not None:
                with fake.lock:
                    fake.pending[key] = failures

        def do_GET(h):
            key = _key(h)
            fail = False
            if key is not None:
                with fake.lock:
                    left = fake.pending.get(key, 0)
                    if left > 0:
                        fake.pending[key] = left - 1
                        fail = True
            if fail:
                h._record()
                code = "SlowDown" if transient_status == 503 else "InternalError"
                return h._reply(
                    transient_status,
                    f"<Error><Code>{code}</Code><Message>Please retry.</Message></Error>"
                    .encode(),
                )
            return orig_get(h)

        handler.do_PUT = do_PUT
        handler.do_GET = do_GET


@pytest.fixture
def transient_s3():
    fakes = []

    def _make(**kw):
        f = TransientS3(**kw)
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
    ("Some *markdown* body with `code`.\n\n- one\n- two\n", "markdown"),
]


@pytest.mark.parametrize("status", [503, 500])
@pytest.mark.parametrize("content,mode", CASES)
def test_object_page_equals_local_page_despite_transient_get_error(
    tmp_path, transient_s3, servers, content, mode, status
):
    s3 = transient_s3(transient_status=status)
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


@pytest.mark.parametrize("status", [503, 500])
def test_object_raw_text_despite_transient_get_error(
    tmp_path, transient_s3, servers, status
):
    s3 = transient_s3(transient_status=status)
    obj = servers(tmp_path, store=object_spec(s3.url))
    content = "raw text\nline two  \n"
    oid = submit_ok(obj, content)
    r = slow_get(obj, f"/n/{oid}/text")
    assert r.status == 200, r.body[:300]
    assert r.text == content
