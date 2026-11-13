from conftest import run_l2m


def test_default_output_in_cwd_replaces_final_extension(tmp_path):
    srcdir = tmp_path / "src"
    srcdir.mkdir()
    workdir = tmp_path / "work"
    workdir.mkdir()
    src = srcdir / "paper.v2.tex"
    src.write_text("Hello world\n", encoding="utf-8")
    res = run_l2m([src], cwd=workdir)
    assert res.returncode == 0, res.stderr
    out = workdir / "paper.v2.md"
    assert out.exists()
    assert not (srcdir / "paper.v2.md").exists()
    assert out.read_text(encoding="utf-8").strip() == "Hello world"


def test_output_option_creates_parent_dirs(tmp_path):
    src = tmp_path / "a.tex"
    src.write_text("\\section{Intro}\n", encoding="utf-8")
    out = tmp_path / "deep" / "nested" / "dir" / "custom.markdown"
    res = run_l2m([src, "-o", out], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert out.read_text(encoding="utf-8").strip() == "## Intro"
    assert not (tmp_path / "a.md").exists()


def test_output_option_relative_path(tmp_path):
    src = tmp_path / "a.tex"
    src.write_text("text\n", encoding="utf-8")
    res = run_l2m(["a.tex", "-o", "x/y.md"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "x" / "y.md").read_text(encoding="utf-8").strip() == "text"


def test_missing_input_file_error(tmp_path):
    res = run_l2m(["does/not/exist.tex"], cwd=tmp_path)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: cannot read 'does/not/exist.tex'"]
    assert not (tmp_path / "exist.md").exists()


def test_missing_input_with_output_option(tmp_path):
    res = run_l2m(["nope.tex", "-o", "out.md"], cwd=tmp_path)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: cannot read 'nope.tex'"]


def test_directory_as_input_is_unreadable(tmp_path):
    (tmp_path / "adir").mkdir()
    res = run_l2m(["adir"], cwd=tmp_path)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: cannot read 'adir'"]
