"""QA round 3 (storage backends checkpoint): backend transparency includes
rendered body equivalence -- for object records in any valid stored form.

Rounds 1 and 2 covered timestamps leaking into markup and read-after-write
behaviour. The scenario still fails. The rendered page is produced by the same
code for both backends, so the only way the bodies can still differ is that the
object backend interprets a stored record differently from what the local
backend gets back. The object payload contract only says `created_at` is an
"ISO 8601 UTC timestamp" and `mode` is the rendering mode. A record written by
another conforming TextDrop instance or provider tooling may therefore use any
ISO 8601 UTC form: fractional seconds of any precision, a `+00:00` offset, or
the basic (no separator) format. The current implementation silently drops the
"Created" line for timestamps its parser rejects (for example nanosecond
precision), so that page no longer matches the local-backend page.

Each seeded record must render exactly like the same note on the local backend,
modulo the note ID and the visible creation timestamp. The timestamp must be
displayed in the normalised `YYYY-MM-DDTHH:MM:SSZ` form (fractions dropped).
"""

import pytest

from test_qa_cp6_round1_backend_equivalence import normalise
from test_storage_backends import (  # noqa: F401  (fixtures)
    TS_RE,
    create_note,
    objstore,
    started,
)

CONTENT = "seeded record equivalence <i>&lt;</i>\nsecond line"


@pytest.mark.parametrize(
    "stored,shown",
    [
        ("2001-02-03T04:05:06Z", "2001-02-03T04:05:06Z"),
        ("2001-02-03T04:05:06.5Z", "2001-02-03T04:05:06Z"),
        ("2001-02-03T04:05:06.123Z", "2001-02-03T04:05:06Z"),
        ("2001-02-03T04:05:06.123456Z", "2001-02-03T04:05:06Z"),
        ("2001-02-03T04:05:06.123456789Z", "2001-02-03T04:05:06Z"),
        ("2001-02-03T04:05:06.123456+00:00", "2001-02-03T04:05:06Z"),
        ("20010203T040506Z", "2001-02-03T04:05:06Z"),
    ],
    ids=["seconds", "frac1", "frac3", "frac6", "frac9", "offset", "basic"],
)
def test_seeded_timestamp_forms_render_like_local(started, objstore, tmp_path, stored, shown):
    seeded_id = "Fmt00001"
    objstore.seed(seeded_id, {"content": CONTENT, "mode": "", "created_at": stored})
    obj = started(["--store", objstore.spec()])
    local = started(["--store", f"local:{tmp_path}"])

    local_id = create_note(local, CONTENT)
    local_page = local.get(f"/n/{local_id}")
    obj_page = obj.get(f"/n/{seeded_id}")
    assert local_page.status == 200
    assert obj_page.status == 200
    assert TS_RE.search(local_page.text)
    assert shown in obj_page.text
    assert normalise(local_page.text, local_id) == normalise(obj_page.text, seeded_id)


@pytest.mark.parametrize(
    "content,mode",
    [
        ("id independent <b>&amp;</b>\nsecond line", None),
        ("# Heading\n\nsome *markdown*\n\n- a\n- b", "markdown"),
    ],
    ids=["plain", "markdown"],
)
def test_rendered_body_identical_without_id_normalisation(started, objstore, tmp_path, content, mode):
    """Rendered pages from both backends must be byte-identical once only the
    visible creation timestamp is normalised: the randomly generated note ID
    is not part of the rendered body, so it cannot make backends diverge."""
    obj = started(["--store", objstore.spec()])
    local = started(["--store", f"local:{tmp_path}"])
    local_id = create_note(local, content, mode)
    obj_id = create_note(obj, content, mode)
    local_page = local.get(f"/n/{local_id}")
    obj_page = obj.get(f"/n/{obj_id}")
    assert local_page.status == 200
    assert obj_page.status == 200
    assert TS_RE.sub("TS", local_page.text) == TS_RE.sub("TS", obj_page.text)
