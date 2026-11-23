"""Acceptance tests for QA round 3 findings on checkpoint 6.

1. Regressions in checkpoints 1-3 (helper functions answering 500, HTTP log
   fields, send_http without body): API mocks / template sets posted to one
   instance were persisted to a file shared through the working directory
   and picked up by unrelated instances started later with the same
   filesystem mocks. With the (default) memory Redis backend, admin-API state
   is per process: a new instance only serves its own filesystem mocks.

2. "restart preserves fs and sets after delete all": with an external Redis
   (HM_REDIS_TYPE=redis), API state lives in Redis and survives a restart.
   The fake Redis below only implements plain string commands
   (GET/SET/DEL/KEYS/PING/SELECT), so the store must not depend on Redis set
   commands.
"""
import fnmatch
import socket
import socketserver
import threading

import pytest

from test_qa_cp5_round1 import FS_YAML, Proc, _behavior, _req


def _templates(path):
    path.mkdir()
    (path / "mocks.yaml").write_text(FS_YAML, encoding="utf-8")
    return path


def test_same_cwd_same_fs_mocks_new_instance_does_not_inherit_api_state(tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    tdir = _templates(tmp_path / "templates")
    p = Proc(cwd, tdir, tmp_path / "a.log")
    try:
        override = _behavior("fs-mock", "/fs", "leaked")
        override["actions"][0]["reply_http"]["status_code"] = 500
        assert _req(p.admin, "POST", "/api/v1/templates", [override])[0] == 200
        assert _req(p.admin, "POST", "/api/v1/template_sets/s1",
                    [_behavior("set-mock", "/set", "leaked-set")])[0] == 200
    finally:
        p.stop()
    p = Proc(cwd, tdir, tmp_path / "b.log")
    try:
        assert _req(p.port, "GET", "/fs") == (200, "from-fs")
        assert _req(p.port, "GET", "/set")[0] == 404
    finally:
        p.stop()


# ------------------------------------------------------------- fake redis


class _FakeRedis:
    def __init__(self):
        self.data = {}
        self.lock = threading.Lock()
        outer = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                while True:
                    try:
                        args = self._read_cmd()
                    except (OSError, ValueError):
                        return
                    if args is None:
                        return
                    try:
                        self.wfile.write(outer.execute(args))
                        self.wfile.flush()
                    except OSError:
                        return

            def _read_cmd(self):
                line = self.rfile.readline()
                if not line:
                    return None
                if not line.startswith(b"*"):
                    raise ValueError("inline commands unsupported")
                n = int(line[1:].strip())
                args = []
                for _ in range(n):
                    ln = int(self.rfile.readline()[1:].strip())
                    args.append(self.rfile.read(ln + 2)[:ln].decode("utf-8"))
                return args

        class S(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.server = S(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever,
                         kwargs={"poll_interval": 0.1}, daemon=True).start()

    @staticmethod
    def _bulk(v):
        if v is None:
            return b"$-1\r\n"
        b = v.encode("utf-8")
        return b"$%d\r\n%s\r\n" % (len(b), b)

    def execute(self, args):
        cmd = args[0].upper()
        a = args[1:]
        with self.lock:
            if cmd in ("PING",):
                return b"+PONG\r\n"
            if cmd in ("SELECT", "AUTH"):
                return b"+OK\r\n"
            if cmd == "GET" and len(a) == 1:
                return self._bulk(self.data.get(a[0]))
            if cmd == "SET" and len(a) >= 2:
                self.data[a[0]] = a[1]
                return b"+OK\r\n"
            if cmd == "DEL" and a:
                n = sum(1 for k in a if self.data.pop(k, None) is not None)
                return b":%d\r\n" % n
            if cmd == "KEYS" and len(a) == 1:
                ks = sorted(k for k in self.data if fnmatch.fnmatchcase(k, a[0]))
                return b"*%d\r\n" % len(ks) + b"".join(self._bulk(k) for k in ks)
            return b"-ERR unknown command '%s'\r\n" % cmd.encode("utf-8")

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_redis():
    r = _FakeRedis()
    yield r
    r.close()


def test_restart_with_external_redis_preserves_fs_and_sets_after_delete_all(tmp_path, fake_redis):
    env = {"HM_REDIS_TYPE": "redis", "HM_REDIS_URL": "redis://127.0.0.1:%d" % fake_redis.port}
    tdir = _templates(tmp_path / "templates")
    p = Proc(tmp_path, tdir, tmp_path / "run1.log", extra_env=env)
    try:
        assert _req(p.admin, "POST", "/api/v1/templates",
                    [_behavior("api-mock", "/api", "from-api")])[0] == 200
        assert _req(p.admin, "POST", "/api/v1/template_sets/s1",
                    [_behavior("set-mock", "/set", "from-set")])[0] == 200
        assert _req(p.admin, "DELETE", "/api/v1/templates")[0] == 204
        assert _req(p.port, "GET", "/set") == (200, "from-set")
    finally:
        p.stop()
    p = Proc(tmp_path, tdir, tmp_path / "run2.log", extra_env=env)
    try:
        assert _req(p.port, "GET", "/fs") == (200, "from-fs")
        assert _req(p.port, "GET", "/set") == (200, "from-set")
        assert _req(p.port, "GET", "/api")[0] == 404
    finally:
        p.stop()
