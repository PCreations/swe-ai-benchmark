"""Library-level tests for appctl_docker using a fake `docker` on PATH."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import appctl_docker as d  # noqa: E402
from appctl_output import OutputError  # noqa: E402

FAKE = r'''#!{python}
import os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write(" ".join(args) + "\n")
state = os.environ.get("FAKE_STATE", "")
if args[:1] == ["inspect"]:
    if state:
        print(state); sys.exit(0)
    sys.exit(1)
if args[:2] in (["volume", "inspect"], ["network", "inspect"]):
    sys.exit(0 if os.environ.get("FAKE_EXISTS") else 1)
if args[:2] in (["network", "connect"], ["network", "disconnect"]):
    sys.exit(1 if os.environ.get("FAKE_FAIL") else 0)
sys.exit(0)
'''


@pytest.fixture
def fake(tmp_path, monkeypatch):
    b = tmp_path / "bin"
    b.mkdir()
    p = b / "docker"
    p.write_text(FAKE.replace("{python}", sys.executable))
    p.chmod(0o755)
    log = tmp_path / "log"
    monkeypatch.setenv("PATH", str(b) + os.pathsep + "/usr/bin:/bin")
    monkeypatch.setenv("FAKE_LOG", str(log))
    for k in ("FAKE_STATE", "FAKE_EXISTS", "FAKE_FAIL"):
        monkeypatch.delenv(k, raising=False)
    return lambda: log.read_text().splitlines() if log.exists() else []


def test_container_status_states(fake, monkeypatch):
    assert d.container_status("x") is None
    monkeypatch.setenv("FAKE_STATE", "running")
    assert d.container_status("x") == "running"
    monkeypatch.setenv("FAKE_STATE", "exited")
    assert d.container_status("x") == "exited"


def test_boot_starts_exited_container(fake, monkeypatch):
    monkeypatch.setenv("FAKE_STATE", "exited")
    assert d.boot_container("web")
    assert "start web" in fake()


def test_boot_running_does_nothing(fake, monkeypatch):
    monkeypatch.setenv("FAKE_STATE", "running")
    d.boot_container("web")
    assert fake() == ["inspect -f {{.State.Status}} web"]


def test_create_volumes_skips_and_labels(fake):
    d.create_volumes("My Site", [{"name": "data"},
                                 {"name": "logs", "skip_volume": True}])
    log = fake()
    creates = [l for l in log if l.startswith("volume create")]
    assert len(creates) == 1
    assert "org.appctl.project=My Site" in creates[0]
    assert creates[0].endswith(d.volume_name("My Site", "data"))


def test_existing_volume_skipped(fake, monkeypatch):
    monkeypatch.setenv("FAKE_EXISTS", "1")
    assert d.create_volumes("p", [{"name": "data"}]) == []


def test_volume_mounts_platform_skip():
    vols = [{"name": "a", "path": "/a", "skip_darwin": True},
            {"name": "b", "path": "/b", "skip_linux": True}]
    assert d.volume_mounts("p", vols, "darwin") == ["p_b:/b"]
    assert d.volume_mounts("p", vols, "linux") == ["p_a:/a"]


def test_network_connect_and_disconnect(fake, monkeypatch, capsys):
    assert d.connect_network("n", "c1")
    assert "c1" in capsys.readouterr().out
    monkeypatch.setenv("FAKE_FAIL", "1")
    with pytest.raises(OutputError) as e:
        d.connect_network("n", "c1")
    assert e.value.message == "There was some error connecting to c1."
    assert d.disconnect_network("n", "c1") is False
    assert ("Warning: Error in disconnecting from Docker network of c1"
            in capsys.readouterr().err)


def test_network_exists(fake, monkeypatch):
    assert d.network_exists("n") is False
    monkeypatch.setenv("FAKE_EXISTS", "1")
    assert d.network_exists("n") is True


def test_prefix_deterministic():
    assert d.project_prefix("Foo.Bar") == d.project_prefix("Foo.Bar")
