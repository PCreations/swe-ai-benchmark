"""Checkpoint 2: stateful / neighborhood-dependent transforms.

Each case is defined by a reference implementation (``ref``) used both to build
the sample output given to the generator and the expected output on new,
longer data. Only the public interface is used: the generator CLI and the
generated module (Python / JavaScript).
"""

from pathlib import Path

import pytest

from conftest import generate, make_sample, run_module, write_file


# ---------------------------------------------------------------- comparison

def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _cell_equal(a, e, loose):
    if isinstance(e, bool) or isinstance(a, bool):
        return type(a) is type(e) and a == e
    na, ne = _num(a), _num(e)
    if isinstance(e, (int, float)) and not loose:
        return isinstance(a, (int, float)) and na == pytest.approx(ne, rel=1e-9, abs=1e-9)
    if loose and na is not None and ne is not None:
        return na == pytest.approx(ne, rel=1e-9, abs=1e-9)
    if loose:
        return str(a) == str(e)
    return type(a) is type(e) and a == e


def check(actual, expected, ext):
    """CSV/TSV cells are text: numeric cells are compared by value, so both
    ``"15"``/``"15.0"`` and ``15`` are accepted for computed numeric columns."""
    loose = ext in ("csv", "tsv")
    assert len(actual) == len(expected), (
        f"row count {len(actual)} != {len(expected)}\n{actual[:20]}\n!=\n{expected[:20]}")
    for i, (a, e) in enumerate(zip(actual, expected)):
        assert isinstance(a, dict), f"row {i} is not an object: {a!r}"
        assert set(a) == set(e), f"row {i} keys {sorted(a)} != {sorted(e)}"
        for k in e:
            assert _cell_equal(a[k], e[k], loose), f"row {i} column {k!r}: {a[k]!r} != {e[k]!r}"


def _clean(v):
    if isinstance(v, float):
        if v.is_integer():
            return int(v)
        return round(v, 12)
    return v


def _rows(rows):
    return [{k: _clean(v) for k, v in r.items()} for r in rows]


# ---------------------------------------------------------------- references

def prefix_sum(rows, col, out, a=1, b=0):
    s, res = 0, []
    for r in rows:
        s += r[col]
        res.append(dict(r, **{out: a * s + b}))
    return res


def prefix_count(rows, out, pred=lambda r: True):
    c, res = 0, []
    for r in rows:
        c += 1 if pred(r) else 0
        res.append(dict(r, **{out: c}))
    return res


def prefix_mean(rows, col, out):
    s, res = 0, []
    for i, r in enumerate(rows):
        s += r[col]
        res.append(dict(r, **{out: s / (i + 1)}))
    return res


def window(rows, w, fn, out):
    res = []
    for i, r in enumerate(rows):
        win = rows[max(0, i - w + 1): i + 1]
        res.append(dict(r, **{out: fn(win)}))
    return res


def segment_on_change(rows, key, out):
    res, seg, prev = [], 1, None
    for i, r in enumerate(rows):
        k = key(r)
        if i > 0 and k != prev:
            seg += 1
        prev = k
        res.append(dict(r, **{out: seg}))
    return res


def fsm(rows, out, initial, rules):
    state, res = initial, []
    for r in rows:
        for pred, target in rules:
            if pred(r):
                state = target
                break
        res.append(dict(r, **{out: state}))
    return res


def keep_where(rows, keep):
    n = len(rows)
    return [r for i, r in enumerate(rows)
            if keep(rows[i - 1] if i > 0 else None, r, rows[i + 1] if i + 1 < n else None)]


# ---------------------------------------------------------------- cases

def _mix(i):
    """Deterministic, well-spread pseudo-random index."""
    return i * i * 5 + i * 3 + i // 7


CASES = {}


def case(name, ext, sample_in, new_in, ref):
    CASES[name] = dict(ext=ext, sample_in=sample_in, new_in=new_in, ref=ref)


# 1. prefix sum (spec example 1)
case("cumsum_csv", "csv",
     [{"t": 1, "value": 10}, {"t": 2, "value": 20}, {"t": 3, "value": 5}, {"t": 4, "value": 15}],
     [{"t": i, "value": (i * 37) % 23 - 5} for i in range(1, 301)],
     lambda rows: prefix_sum(rows, "value", "cumulative"))

# 2. prefix sum with affine coefficients: balance = 1000 - cumsum(spent)
case("balance_affine_json", "json",
     [{"id": i + 1, "spent": s} for i, s in enumerate([100, 50, 200, 25, 75, 10])],
     [{"id": i, "spent": (i * 29) % 90 + 1} for i in range(1, 201)],
     lambda rows: prefix_sum(rows, "spent", "balance", a=-1, b=1000))

# 3. prefix row count (ids not sequential, so not a linear map of id)
case("row_count_jsonl", "jsonl",
     [{"id": v, "name": f"r{v}"} for v in [5, 9, 2, 14, 7, 30]],
     [{"id": (i * 7919) % 10007, "name": f"n{i}"} for i in range(1, 251)],
     lambda rows: prefix_count(rows, "seq"))

# 4. prefix count of a predicate (status == "error")
_ST = ["ok", "error", "warn", "ok", "error"]
case("error_count_jsonl", "jsonl",
     [{"id": i + 1, "status": s} for i, s in enumerate(
         ["ok", "error", "ok", "warn", "error", "error", "ok", "warn", "error", "ok"])],
     [{"id": i, "status": _ST[_mix(i) % 5]} for i in range(1, 251)],
     lambda rows: prefix_count(rows, "n_errors", lambda r: r["status"] == "error"))

# 5. prefix mean
case("running_mean_jsonl", "jsonl",
     [{"id": i + 1, "value": v} for i, v in enumerate([4, 8, 6, 2, 10, 0])],
     [{"id": i, "value": (i * 13) % 17} for i in range(1, 251)],
     lambda rows: prefix_mean(rows, "value", "mean"))

# 6. window mean W=3 (spec example 2)
case("avg3_jsonl", "jsonl",
     [{"id": i + 1, "score": s} for i, s in enumerate([10, 20, 30, 40])],
     [{"id": i, "score": (i * 31) % 50} for i in range(1, 301)],
     lambda rows: window(rows, 3, lambda w: sum(r["score"] for r in w) / len(w), "avg3"))

# 7. window sum W=5
case("sum5_json", "json",
     [{"id": i + 1, "x": x} for i, x in enumerate([3, 1, 4, 1, 5, 9, 2, 6])],
     [{"id": i, "x": (i * 7) % 10} for i in range(1, 201)],
     lambda rows: window(rows, 5, lambda w: sum(r["x"] for r in w), "sum5"))

# 8. window count of predicate W=3
_ST2 = ["ok", "error", "ok", "ok", "error", "ok", "error"]
case("errors_last3_jsonl", "jsonl",
     [{"id": i + 1, "status": s} for i, s in enumerate(
         ["ok", "error", "error", "ok", "ok", "error", "ok", "ok", "ok", "error"])],
     [{"id": i, "status": _ST2[_mix(i) % 7]} for i in range(1, 251)],
     lambda rows: window(rows, 3, lambda w: sum(1 for r in w if r["status"] == "error"), "errors_last3"))

# 9. window sum W=10 (larger than the buffers used below)
case("sum10_jsonl", "jsonl",
     [{"id": i, "v": (i * 7) % 11 + 1} for i in range(1, 26)],
     [{"id": i, "v": (i * 5) % 13} for i in range(1, 301)],
     lambda rows: window(rows, 10, lambda w: sum(r["v"] for r in w), "sum10"))


# 10. segment id on threshold crossing (spec example 3)
def _levels(n):
    rows, high, left, i = [], False, 2, 0
    while len(rows) < n:
        i += 1
        lvl = round(1.5 + (i % 5) * 0.25, 2) if high else round(0.1 + (i % 5) * 0.1, 2)
        rows.append({"t": len(rows) + 1, "level": lvl})
        left -= 1
        if left == 0:
            high = not high
            left = (i * 3) % 4 + 1
    return rows


case("segment_threshold_tsv", "tsv",
     [{"t": i + 1, "level": v} for i, v in enumerate([0.1, 0.2, 1.5, 1.6, 0.3, 0.4])],
     _levels(250),
     lambda rows: segment_on_change(rows, lambda r: r["level"] >= 1.0, "segment_id"))


# 11. session id increments whenever `user` changes from the previous row
def _users(n):
    us, rows, i = ["ann", "bob", "cat", "dan"], [], 0
    while len(rows) < n:
        i += 1
        u = us[(i * 3) % 4]
        for _ in range((i * 5) % 3 + 1):
            rows.append({"id": len(rows) + 1, "user": u})
    return rows[:n]


case("session_change_jsonl", "jsonl",
     [{"id": i + 1, "user": u} for i, u in enumerate(["a", "a", "b", "b", "b", "a", "c", "c", "a"])],
     _users(250),
     lambda rows: segment_on_change(rows, lambda r: r["user"], "session_id"))

# 12. mode switched by marker events, otherwise kept
_EV = ["tick", "start", "ping", "tick", "stop", "tick", "start", "start", "ping", "stop", "stop"]
case("mode_events_csv", "csv",
     [{"id": i + 1, "event": e} for i, e in enumerate(
         ["tick", "start", "tick", "ping", "stop", "tick", "start", "start", "stop", "ping", "tick", "stop"])],
     [{"id": i, "event": _EV[_mix(i) % 11]} for i in range(1, 251)],
     lambda rows: fsm(rows, "mode", "idle",
                      [(lambda r: r["event"] == "start", "running"),
                       (lambda r: r["event"] == "stop", "idle")]))


# 13. hysteresis thresholds: temp >= hi -> "hot", temp <= lo -> "cold", else keep
def _temps(n):
    rows = [{"id": 1, "temp": 2}]
    for i in range(2, n + 1):
        k = (i * 7 + i // 4) % 10
        t = 98 if k == 0 else 1 if k == 1 else 35 + (i * 11) % 31
        rows.append({"id": i, "temp": t})
    return rows


case("hysteresis_jsonl", "jsonl",
     [{"id": i + 1, "temp": t} for i, t in enumerate([10, 50, 55, 95, 60, 45, 30, 5, 70, 92, 50, 3, 40])],
     _temps(250),
     lambda rows: fsm(rows, "phase", "cold",
                      [(lambda r: r["temp"] >= 90, "hot"), (lambda r: r["temp"] <= 10, "cold")]))

# 14. drop row i when row i+1 has status == "retry" (one-row lookahead)
_ST3 = ["ok", "retry", "fail", "ok", "retry", "retry", "ok"]
case("drop_before_retry_jsonl", "jsonl",
     [{"id": i + 1, "status": s, "val": v} for i, (s, v) in enumerate(zip(
         ["ok", "ok", "retry", "retry", "ok", "fail", "retry", "ok", "fail", "retry", "ok", "retry"],
         [7, 3, 9, 1, 4, 8, 2, 6, 5, 0, 11, 12]))],
     [{"id": i, "status": _ST3[_mix(i) % 7], "val": (i * 17) % 23} for i in range(1, 301)],
     lambda rows: keep_where(rows, lambda p, r, n: n is None or n["status"] != "retry"))

# 15. keep only the first row of each run of equal `v` (compare with previous row)
case("dedupe_keep_first_csv", "csv",
     [{"t": i + 1, "v": v} for i, v in enumerate([1, 1, 2, 2, 2, 3, 1, 1, 4, 5, 5])],
     [{"t": i, "v": (i // ((i % 3) + 1)) % 4} for i in range(1, 301)],
     lambda rows: keep_where(rows, lambda p, r, n: p is None or p["v"] != r["v"]))

# 16. keep only the last row of each run of equal `v` (compare with next row)
case("dedupe_keep_last_jsonl", "jsonl",
     [{"t": i + 1, "v": v} for i, v in enumerate([1, 1, 2, 2, 2, 3, 1, 1, 4, 5, 5])],
     [{"t": i, "v": (i // ((i % 3) + 1)) % 4} for i in range(1, 301)],
     lambda rows: keep_where(rows, lambda p, r, n: n is None or n["v"] != r["v"]))

# 17. drop the first row of each group of consecutive equal `group`
case("drop_group_first_json", "json",
     [{"id": i + 1, "group": g} for i, g in enumerate(["a", "a", "a", "b", "b", "c", "c", "c", "a", "d", "d"])],
     [{"id": i, "group": "abcd"[(i // ((i % 4) + 2)) % 4]} for i in range(1, 251)],
     lambda rows: keep_where(rows, lambda p, r, n: p is not None and p["group"] == r["group"]))


# 18. spec example 4 style: per-row filter + lookahead filter + per-row column changes
def _dup_ref(rows):
    kept = keep_where(rows, lambda p, r, n: r["status"] != "duplicate"
                      and (n is None or n["status"] != "duplicate"))
    return [{"i": r["i"], "status": r["status"], "name": r["name"].upper()} for r in kept]


_ST4 = ["start", "ok", "duplicate", "ok", "ok", "duplicate", "duplicate", "ok"]
case("duplicate_combo_json", "json",
     [{"i": i + 1, "status": s, "name": nm, "note": f"x{i}"} for i, (s, nm) in enumerate(zip(
         ["start", "ok", "duplicate", "ok", "ok", "duplicate", "duplicate", "ok", "start", "ok", "ok"],
         ["al", "bo", "cy", "di", "ed", "fa", "gu", "hi", "io", "jo", "ka"]))],
     [{"i": i, "status": _ST4[_mix(i) % 8], "name": f"nm{i}", "note": "q"} for i in range(1, 301)],
     _dup_ref)


# 19. combination: drop column, linear, constant, prefix sum, window mean
def _combo_ref(rows):
    out, s = [], 0
    for i, r in enumerate(rows):
        s += r["amount"]
        prev = rows[i - 1]["amount"] if i > 0 else None
        avg2 = r["amount"] if prev is None else (r["amount"] + prev) / 2
        out.append({"id": r["id"], "amount_cents": r["amount"] * 100, "total": s,
                    "avg2": avg2, "source": "api"})
    return out


case("combo_jsonl", "jsonl",
     [{"id": i + 1, "amount": a, "region": rg} for i, (a, rg) in enumerate(zip(
         [5, 3, 8, 2, 7, 1, 6], ["eu", "us", "eu", "as", "us", "eu", "as"]))],
     [{"id": i, "amount": (i * 11) % 19, "region": "eu"} for i in range(1, 301)],
     _combo_ref)


# ---------------------------------------------------------------- helpers

def _setup(tmp_path, name, lang):
    c = CASES[name]
    sample_out = _rows(c["ref"](c["sample_in"]))
    sample = make_sample(tmp_path / "s", c["ext"], c["sample_in"], sample_out)
    out = generate("dyna", sample, tmp_path / "gen", lang)
    return c, sample, out


def _new_data(tmp_path, c):
    data = write_file(tmp_path / f"data.{c['ext']}", c["ext"], c["new_in"])
    return data, _rows(c["ref"](c["new_in"]))


# ---------------------------------------------------------------- tests

@pytest.mark.parametrize("name", sorted(CASES))
def test_stateful_reproduces_sample(tmp_path, lang, name):
    c, sample, out = _setup(tmp_path, name, lang)
    rows = run_module(lang, out, "dyna", sample / f"input.{c['ext']}", buffer=2, work=tmp_path)
    check(rows, _rows(c["ref"](c["sample_in"])), c["ext"])


@pytest.mark.parametrize("name", sorted(CASES))
def test_stateful_generalizes_with_small_buffer(tmp_path, lang, name):
    c, _, out = _setup(tmp_path, name, lang)
    data, expected = _new_data(tmp_path, c)
    for buffer in (1, 3, 1024):
        rows = run_module(lang, out, "dyna", data, buffer=buffer, work=tmp_path)
        check(rows, expected, c["ext"])


@pytest.mark.parametrize("name", sorted(CASES))
def test_stateful_resume_across_runs(tmp_path, lang, name):
    c, _, out = _setup(tmp_path, name, lang)
    data, expected = _new_data(tmp_path, c)
    cache = tmp_path / "cache"
    collected = []
    for k in (1, 2, 7, 13):
        part = run_module(lang, out, "dyna", data, buffer=3, cache_dir=cache, limit=k, work=tmp_path)
        assert len(part) == k
        collected += part
    collected += run_module(lang, out, "dyna", data, buffer=3, cache_dir=cache, work=tmp_path)
    check(collected, expected, c["ext"])


@pytest.mark.parametrize("name", ["sum10_jsonl", "drop_before_retry_jsonl", "dedupe_keep_last_jsonl",
                                  "segment_threshold_tsv", "combo_jsonl"])
def test_stateful_resume_one_row_at_a_time(tmp_path, lang, name):
    """Resume after every single output row with buffer=1 for the first rows,
    then consume the rest; state must survive each process boundary."""
    c, _, out = _setup(tmp_path, name, lang)
    data, expected = _new_data(tmp_path, c)
    cache = tmp_path / "cache"
    collected = []
    for _ in range(12):
        part = run_module(lang, out, "dyna", data, buffer=1, cache_dir=cache, limit=1, work=tmp_path)
        assert len(part) == 1
        collected += part
    collected += run_module(lang, out, "dyna", data, buffer=1, cache_dir=cache, work=tmp_path)
    check(collected, expected, c["ext"])


def test_resume_mid_stream_with_full_cache_rerun(tmp_path, lang):
    """A run with cache that consumes everything must equal a run without cache."""
    c, _, out = _setup(tmp_path, "avg3_jsonl", lang)
    data, expected = _new_data(tmp_path, c)
    cache = tmp_path / "cache"
    check(run_module(lang, out, "dyna", data, buffer=2, cache_dir=cache, work=tmp_path), expected, "jsonl")
    check(run_module(lang, out, "dyna", data, buffer=2, work=tmp_path), expected, "jsonl")


@pytest.mark.parametrize("lang_name", ["python", "javascript"])
@pytest.mark.parametrize("name", ["cumsum_csv", "segment_threshold_tsv", "drop_before_retry_jsonl"])
def test_stateful_generation_is_byte_identical(tmp_path, lang_name, name):
    c = CASES[name]
    sample = make_sample(tmp_path / "s", c["ext"], c["sample_in"], _rows(c["ref"](c["sample_in"])))
    a = generate("dyna", sample, tmp_path / "a", lang_name)
    b = generate("dyna", sample, tmp_path / "b", lang_name)

    def files(root):
        return {str(p.relative_to(root)): p.read_bytes()
                for p in sorted(Path(root).rglob("*"))
                if p.is_file() and "__pycache__" not in p.parts}

    assert files(a) and files(a) == files(b)
