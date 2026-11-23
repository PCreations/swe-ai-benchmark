"""Acceptance tests reproducing QA round 3 findings (checkpoint 1).

YAML is written without indentation so literal tabs survive textwrap.dedent.
"""
import json
import os
import socket
import subprocess
import sys
import time
import http.client
from pathlib import Path

HMOCK = Path(__file__).resolve().parents[2] / "hmock.py"
HTTP_LOG_FIELDS = ("http_path", "http_method", "http_host", "http_req", "http_res")


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_http_log_required_fields_on_stdout(tmp_path):
    # QA reads the structured log stream from the process's stdout; the
    # request/response record with all required fields must appear there.
    tdir = tmp_path / "templates"
    tdir.mkdir()
    (tdir / "p.yaml").write_text(
        "- key: ping\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /ping\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: OK\n",
        encoding="utf-8",
    )
    port = _free_port()
    env = dict(os.environ, HM_TEMPLATES_DIR=str(tdir), HM_HTTP_PORT=str(port),
               HM_HTTP_HOST="127.0.0.1", PYTHONUNBUFFERED="1")
    env.pop("HM_LOG_LEVEL", None)
    out_path = tmp_path / "stdout.log"
    err_path = tmp_path / "stderr.log"
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        proc = subprocess.Popen([sys.executable, str(HMOCK)], cwd=str(tmp_path), env=env,
                                stdin=subprocess.DEVNULL, stdout=out, stderr=err)
    try:
        deadline = time.monotonic() + 15
        while True:
            assert proc.poll() is None, err_path.read_text()
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                assert time.monotonic() < deadline, "server not ready"
                time.sleep(0.1)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", "/ping")
        resp = conn.getresponse()
        assert resp.read() == b"OK"
        conn.close()

        rec = None
        deadline = time.monotonic() + 8
        while rec is None and time.monotonic() < deadline:
            for line in out_path.read_text(errors="replace").splitlines():
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and all(f in obj for f in HTTP_LOG_FIELDS):
                    rec = obj
            if rec is None:
                time.sleep(0.1)
        assert rec is not None, "stdout:\n%s\nstderr:\n%s" % (
            out_path.read_text(), err_path.read_text())
        assert rec["http_method"] == "GET"
        assert rec["http_res"] == "OK"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_body_template_with_tabs_and_newline_inside_action(start_server):
    # Template delimiters separated from the expression by tabs and a
    # tab-indented line break; whitespace is normalized before parsing.
    yaml = (
        "- key: wsbody\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /wsbody\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: {{-\t.HTTPPath\n"
        "\t\t-}}\n"
    )
    srv = start_server({"ws.yaml": yaml})
    r = srv.get("/wsbody")
    assert r.status == 200
    assert r.text == "/wsbody"
