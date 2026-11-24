"""QA round 1 (checkpoint 2): rowid is the 1-based source-file row number.

The header occupies line 1 of the source file, so the first data row has
rowid 2, the second rowid 3, and so on.
"""
from conftest import register


def _objects(client, remote, path, content, extra=()):
    register(path, content)
    r = client.convert(remote + path)
    assert r.status == 200, (r.status, r.body)
    endpoint = r.json()["endpoint"]
    d = client.get(endpoint, [("_shape", "objects")] + list(extra))
    assert d.status == 200, (d.status, d.body)
    body = d.json()
    assert body["ok"] is True
    return body


def test_shape_objects_includes_rowid_from_source_line(client, remote):
    body = _objects(client, remote, "/qa1cp2/objects.csv",
                    b"name,age\nAlice,30\nBob,25\n")
    assert body["columns"] == ["name", "age"]
    assert body["rows"][0] == {"rowid": 2, "name": "Alice", "age": 30}
    assert body["rows"][1] == {"rowid": 3, "name": "Bob", "age": 25}


def test_rowid_ignores_sort(client, remote):
    body = _objects(client, remote, "/qa1cp2/sorted.csv",
                    b"name,age\nCarol,40\nAlice,30\nBob,25\n",
                    [("_sort", "name")])
    assert [r["name"] for r in body["rows"]] == ["Alice", "Bob", "Carol"]
    assert [r["rowid"] for r in body["rows"]] == [3, 4, 2]


def test_rowid_sequential_all_rows(client, remote):
    content = b"id,label\n" + b"".join(
        b"%d,item%d\n" % (i, i) for i in range(1, 6))
    body = _objects(client, remote, "/qa1cp2/seq.csv", content)
    assert [r["rowid"] for r in body["rows"]] == [2, 3, 4, 5, 6]
