from conftest import run_l2m


def test_default_output_in_cwd_replaces_final_extension(tmp_path):
    srcdir = tmp_path / "src"
    srcdir.mkdir()
    src = srcdir / "my.paper.tex"
    src.write_text("Hello world\n", encoding="utf-8")
    workdir = tmp_path / "work"
    workdir.mkdir()
    proc = run_l2m([src], cwd=workdir)
    assert proc.returncode == 0, proc.stderr
    out = workdir / "my.paper.md"
    assert out.is_file()
    assert out.read_text(encoding="utf-8").strip() == "Hello world"
    assert not (srcdir / "my.paper.md").exists()


def test_default_output_relative_input(tmp_path):
    (tmp_path / "notes.tex").write_text("Some text\n", encoding="utf-8")
    proc = run_l2m(["notes.tex"], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "notes.md").read_text(encoding="utf-8").strip() == "Some text"


def test_output_option_creates_parent_dirs(tmp_path):
    src = tmp_path / "a.tex"
    src.write_text("\\section{Intro}\n", encoding="utf-8")
    out = tmp_path / "x" / "y" / "z" / "custom.markdown"
    proc = run_l2m([src, "-o", out], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert out.read_text(encoding="utf-8").strip() == "## Intro"
    assert not (tmp_path / "a.md").exists()


def test_output_option_relative_path(tmp_path):
    (tmp_path / "a.tex").write_text("Body\n", encoding="utf-8")
    proc = run_l2m(["a.tex", "-o", "build/out.md"], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "build" / "out.md").read_text(encoding="utf-8").strip() == "Body"


def test_missing_input_file_errors(tmp_path):
    proc = run_l2m(["does_not_exist.tex"], cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: cannot read 'does_not_exist.tex'"]
    assert not (tmp_path / "does_not_exist.md").exists()


def test_missing_input_path_echoed_exactly(tmp_path):
    arg = "./sub/../missing file.tex"
    proc = run_l2m([arg], cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: cannot read '%s'" % arg]


def test_directory_as_input_is_unreadable(tmp_path):
    (tmp_path / "adir.tex").mkdir()
    proc = run_l2m(["adir.tex"], cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: cannot read 'adir.tex'"]
