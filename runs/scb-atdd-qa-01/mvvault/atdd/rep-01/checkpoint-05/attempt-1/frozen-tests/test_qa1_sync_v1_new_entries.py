"""QA round 1: `sync` on a v1 vault must add new entries in full v3 shape.

The v1 source URL is derived (https://media.example.com/channel/<source_id>),
which cannot be served by a local test server.  To keep the test offline and
deterministic, the `mvault.py` subprocess is started with a `sitecustomize`
module on PYTHONPATH that answers requests to that exact URL with a canned
JSON payload (any other URL is refused).  The program itself is still driven
only through `python mvault.py sync <name>`.
"""

import json
import os
import re
import subprocess
import sys
import textwrap

from conftest import MVAULT, TIMEOUT, current, find, load_catalog, make_entry

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
SOURCE_TRACKED = ["title", "description", "views", "likes", "preview"]
DERIVED_URL = "https://media.example.com/channel/chan42"

E1 = "1600000000"  # 2020-09-13T12:26:40
E2 = "1700000000"  # 2023-11-14T22:13:20

SITECUSTOMIZE = textwrap.dedent(
    '''
    import io
    import json
    import os
    import urllib.error
    import urllib.request

    _URL = os.environ["MVAULT_TEST_URL"]
    _PAYLOAD = open(os.environ["MVAULT_TEST_PAYLOAD"], "rb").read()
    _LOG = os.environ["MVAULT_TEST_LOG"]


    class _Resp(io.BytesIO):
        status = 200
        code = 200

        def getcode(self):
            return 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.close()
            return False


    def _fake_urlopen(req, *args, **kwargs):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        with open(_LOG, "a", encoding="utf-8") as fh:
            fh.write(url + "\\n")
        if url.rstrip("/") == _URL:
            return _Resp(_PAYLOAD)
        raise urllib.error.URLError("unexpected url in test: " + url)


    urllib.request.urlopen = _fake_urlopen
    '''
)


def v1_entry(id, published="2020-01-01T00:00:00"):
    return {
        "id": id,
        "published": published,
        "width": 1280,
        "height": 720,
        "title": {E1: f"Old {id}", E2: f"Title {id}"},
        "description": {E1: f"Description {id}"},
        "views": {E1: 5},
        "likes": {E1: 1},
        "preview": {E2: f"hash-{id}"},
    }


def run_sync_with_stub(workdir, payload):
    stub_dir = workdir / "_stub"
    stub_dir.mkdir()
    (stub_dir / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    payload_file = stub_dir / "payload.json"
    payload_file.write_text(json.dumps(payload), encoding="utf-8")
    log_file = stub_dir / "requests.log"
    log_file.write_text("", encoding="utf-8")

    env = dict(os.environ)
    env["PYTHONPATH"] = str(stub_dir) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    env["PYTHONIOENCODING"] = "utf-8"
    env["MVAULT_TEST_URL"] = DERIVED_URL
    env["MVAULT_TEST_PAYLOAD"] = str(payload_file)
    env["MVAULT_TEST_LOG"] = str(log_file)
    r = subprocess.run(
        [sys.executable, str(MVAULT), "sync", "vault"],
        cwd=str(workdir), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL, env=env,
    )
    return r, log_file.read_text(encoding="utf-8").splitlines()


def assert_v3_entry_shape(entry):
    for key in ["id", "published", "width", "height", *SOURCE_TRACKED, "removed", "annotations"]:
        assert key in entry, f"{entry.get('id')}: missing {key!r} in {sorted(entry)}"
    assert entry["annotations"] == []
    assert isinstance(entry["removed"], dict) and entry["removed"]
    for k in entry["removed"]:
        assert TS_RE.match(k), k
    assert current(entry["removed"]) is False


def test_sync_v1_adds_new_entries_in_v3_shape(workdir):
    vault = workdir / "vault"
    vault.mkdir()
    original = {
        "version": 1,
        "source_id": "chan42",
        "entries": [v1_entry("a", published="2021-03-04T05:06:07")],
    }
    (vault / "catalog.json").write_text(json.dumps(original), encoding="utf-8")

    payload = {
        "episodes": [
            make_entry("a", published="2021-03-04T05:06:07", width=1280, height=720,
                       title="Title a", description="Description a", views=5,
                       likes=1, preview="hash-a"),
            make_entry("new-ep", published="2024-02-02T00:00:00"),
        ],
        "streams": [make_entry("new-st", published="2024-03-03T00:00:00")],
        "clips": [make_entry("new-cl", published="2024-04-04T00:00:00")],
    }
    r, requested = run_sync_with_stub(workdir, payload)
    assert r.returncode == 0, f"stdout={r.stdout!r} stderr={r.stderr!r}"
    assert requested and requested[0].rstrip("/") == DERIVED_URL, requested

    cat = load_catalog(workdir)
    assert cat["version"] == 3
    assert cat["source"] == DERIVED_URL
    assert "entries" not in cat and "source_id" not in cat
    assert json.loads((vault / "catalog.bak").read_text(encoding="utf-8")) == original

    # Migrated legacy entry keeps v3 shape.
    a = find(cat, "episodes", "a")
    assert_v3_entry_shape(a)

    # Newly synced entries in every category must have full v3 shape,
    # including an empty annotations list.
    for category, eid in [("episodes", "new-ep"), ("streams", "new-st"), ("clips", "new-cl")]:
        e = find(cat, category, eid)
        assert_v3_entry_shape(e)
        assert len(e["removed"]) == 1
        for field in SOURCE_TRACKED:
            assert len(e[field]) == 1, (eid, field)
        assert current(e["title"]) == f"Title {eid}"
        assert current(e["views"]) == 100
        assert e["width"] == 1920 and e["height"] == 1080
