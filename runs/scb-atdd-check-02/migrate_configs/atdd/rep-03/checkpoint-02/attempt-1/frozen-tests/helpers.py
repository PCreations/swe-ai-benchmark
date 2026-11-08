"""Helpers for acceptance tests of migrate.py (public CLI only)."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"


def run_migrate(*args, cwd=None):
    return subprocess.run(
        [sys.executable, str(MIGRATE), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        cwd=str(cwd or ROOT),
        timeout=60,
    )


def write_rules(path: Path, rules: dict) -> Path:
    path.write_text(json.dumps(rules, indent=2), encoding="utf-8")
    return path


def write_file(base: Path, rel: str, content: str) -> Path:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def events(stdout: str):
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    return [json.loads(ln) for ln in lines]


def events_by_file(stdout: str):
    result = {}
    for ev in events(stdout):
        assert ev["event"] == "file_updated"
        assert ev["file"] not in result, f"duplicate event for {ev['file']}"
        result[ev["file"]] = ev["rules_applied"]
    return result


# ---------------------------------------------------------------------------
# YAML loading: use PyYAML / ruamel if the program declared one, otherwise a
# minimal parser for the simple block-style subset used in these tests.
# ---------------------------------------------------------------------------

def load_yaml(text: str):
    try:
        import yaml  # type: ignore

        return yaml.safe_load(text)
    except ImportError:
        pass
    try:
        from ruamel.yaml import YAML  # type: ignore

        return _plain(YAML(typ="safe").load(text))
    except ImportError:
        pass
    return _MiniYaml(text).parse()


def _plain(obj):
    if isinstance(obj, dict):
        return {str(k): _plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_plain(v) for v in obj]
    return obj


def _scalar(s: str):
    s = s.strip()
    if s == "" or s in ("null", "~", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if (s.startswith('"') and s.endswith('"')) and len(s) >= 2:
        return json.loads(s)
    if (s.startswith("'") and s.endswith("'")) and len(s) >= 2:
        return s[1:-1].replace("''", "'")
    if s.startswith("[") or s.startswith("{"):
        try:
            return json.loads(s)
        except ValueError:
            pass
        if s == "[]":
            return []
        if s == "{}":
            return {}
        if s.startswith("[") and s.endswith("]"):
            return [_scalar(x) for x in s[1:-1].split(",")]
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s


class _MiniYaml:
    def __init__(self, text):
        self.lines = []
        for raw in text.splitlines():
            stripped = raw.split(" #")[0].rstrip() if not raw.lstrip().startswith("#") else ""
            if stripped.strip() == "" or stripped.strip() == "---":
                continue
            indent = len(stripped) - len(stripped.lstrip(" "))
            self.lines.append((indent, stripped.strip()))
        self.i = 0

    def parse(self):
        if not self.lines:
            return None
        return self._block(self.lines[0][0])

    def _block(self, indent):
        if self.lines[self.i][1].startswith("- ") or self.lines[self.i][1] == "-":
            return self._list(indent)
        return self._map(indent)

    def _value_after(self, rest, parent_indent, allow_same_indent_list):
        if rest != "":
            return _scalar(rest)
        if self.i < len(self.lines):
            ni, nt = self.lines[self.i]
            if ni > parent_indent:
                return self._block(ni)
            if allow_same_indent_list and ni == parent_indent and (nt.startswith("- ") or nt == "-"):
                return self._list(ni)
        return None

    def _map(self, indent):
        out = {}
        while self.i < len(self.lines):
            ind, txt = self.lines[self.i]
            if ind < indent:
                break
            if ind > indent:
                raise ValueError(f"bad indent: {txt}")
            if txt.startswith("- "):
                break
            key, _, rest = txt.partition(":")
            key = key.strip()
            if key[:1] in "\"'":
                key = _scalar(key)
            self.i += 1
            out[key] = self._value_after(rest.strip(), indent, True)
        return out

    def _list(self, indent):
        out = []
        while self.i < len(self.lines):
            ind, txt = self.lines[self.i]
            if ind != indent or not (txt.startswith("- ") or txt == "-"):
                break
            item = txt[1:].strip()
            if item == "":
                self.i += 1
                out.append(self._value_after("", indent, False))
            elif ":" in item and not item.startswith(("'", '"', "[", "{")):
                # inline map start inside list item
                sub_indent = indent + 2
                self.lines[self.i] = (sub_indent, item)
                out.append(self._map(sub_indent))
            else:
                self.i += 1
                out.append(_scalar(item))
        return out
