from conftest import run_l2m


def test_default_output_in_cwd_replaces_final_extension(tmp_path):
    srcdir = tmp_path / "src"
    srcdir.mkdir()
    workdir = tmp_path / "work"
    workdir.mkdir()
    src = srcdir / "paper.v1.tex"
    src.write_text("\\section{Intro}\n", encoding="utf-8")
    proc = run_l2m([str(src)], workdir)
    assert proc.returncode == 0, proc.stderr
    out = workdir / "paper.v1.md"
    assert out.exists()
    assert not (srcdir / "paper.v1.md").exists()
    assert out.read_text(encoding="utf-8").strip() == "## Intro"


def test_default_output_with_relative_input(tmp_path):
    (tmp_path / "doc.tex").write_text("\\textbf{hi}\n", encoding="utf-8")
    proc = run_l2m(["doc.tex"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "doc.md").read_text(encoding="utf-8").strip() == "**hi**"


def test_explicit_output_creates_parent_dirs(tmp_path):
    src = tmp_path / "a.tex"
    src.write_text("\\emph{x}\n", encoding="utf-8")
    out = tmp_path / "deep" / "er" / "custom.txt"
    proc = run_l2m([str(src), "-o", str(out)], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert out.read_text(encoding="utf-8").strip() == "_x_"
    assert not (tmp_path / "a.md").exists()


def test_missing_input_errors(tmp_path):
    proc = run_l2m(["nope/missing.tex"], tmp_path)
    assert proc.returncode == 1
    assert proc.stderr == "Error: cannot read 'nope/missing.tex'\n"
    assert list(tmp_path.iterdir()) == []


def test_unreadable_input_directory_errors(tmp_path):
    (tmp_path / "dir.tex").mkdir()
    proc = run_l2m(["dir.tex"], tmp_path)
    assert proc.returncode == 1
    assert proc.stderr == "Error: cannot read 'dir.tex'\n"
