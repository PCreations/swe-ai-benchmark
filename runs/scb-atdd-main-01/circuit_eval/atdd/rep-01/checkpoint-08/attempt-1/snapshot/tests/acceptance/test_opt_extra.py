"""Extra checks for `opt` beyond the base acceptance suite."""
import json


def _opt(run, tmp_path, text, out, *extra, name="t.circ"):
    (tmp_path / name).write_text(text)
    r = run(["opt", name, "-o", out, *extra, "--json"], cwd=tmp_path)
    assert r.code == 0, (r.out, r.err)
    return (tmp_path / out).read_text()


def _equiv(run, tmp_path, a, b):
    r = run(["equiv", a, b, "--max-input-bits", "16", "--json"], cwd=tmp_path)
    assert r.code == 0, (r.out, r.err)
    assert json.loads(r.out)["equivalent"] is True


def test_absorption_through_wire(run, tmp_path):
    text = _opt(run, tmp_path, "input a b\noutput y\nwire t\nt = AND(a, b)\ny = OR(a, t)\n",
                "o.circ")
    _equiv(run, tmp_path, "t.circ", "o.circ")
    assert "y = a" in text
    assert "wire" not in text


def test_constant_output_to_bench(run, tmp_path):
    _opt(run, tmp_path, "input a b\noutput y z\ny = AND(a, NOT(a))\nz = OR(b, 1)\n",
         "o.bench")
    _equiv(run, tmp_path, "t.circ", "o.bench")


def test_mux_to_bench(run, tmp_path):
    _opt(run, tmp_path, "input a b s\noutput y\ny = ITE(s, a, NOT(b))\n", "o.bench")
    _equiv(run, tmp_path, "t.circ", "o.bench")


def test_verify_plain_mode(run, tmp_path):
    (tmp_path / "t.circ").write_text("input a b\noutput y\ny = NAND(a, b)\n")
    r = run(["opt", "t.circ", "-o", "o.circ", "--verify", "--max-input-bits", "4"],
            cwd=tmp_path)
    assert r.code == 0, (r.out, r.err)


def test_invalid_pass_name(run, tmp_path):
    (tmp_path / "t.circ").write_text("input a b\noutput y\ny = AND(a, b)\n")
    r = run(["opt", "t.circ", "-o", "o.circ", "--passes", "bogus", "--json"], cwd=tmp_path)
    assert r.code == 1
    assert json.loads(r.out)["error"]["type"] == "CliUsageError"


def test_vector_concat_and_slices(run, tmp_path):
    src = ("input a[3:0] b[1:0]\noutput y[3:0] z[1:0]\nwire t[3:0]\n"
           "t = {a[3:2], a[1:0]}\ny = AND(t, 0b1111)\nz = XOR({b[1], b[0]}, 0b11)\n")
    text = _opt(run, tmp_path, src, "o.circ")
    _equiv(run, tmp_path, "t.circ", "o.circ")
    assert "y = a" in text
