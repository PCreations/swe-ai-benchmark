"""Redaction of sensitive strings and the persistent usage ledger.

The ledger enforces *harness-side* caps (call count, estimated API-equivalent
USD, calls per day) before every model invocation. These caps are internal
safety nets; they say nothing about remaining subscription quota.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-~+/]{8,}=*"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)(\"?(?:access|refresh|oauth|id)_?token\"?\s*[:=]\s*\"?)[^\s\",}]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(\"?api_?key\"?\s*[:=]\s*\"?)[^\s\",}]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
]


def redact(text: str) -> str:
    """Remove API keys, bearer/OAuth tokens and e-mail addresses from PLAIN text.

    Never apply this to serialized JSON: a pattern can swallow part of an escape
    sequence (``\\n@pytest.fixture`` looks like an e-mail) and corrupt the JSON.
    Use ``redact_jsonl`` / ``redact_obj`` for JSON.
    """
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


def redact_obj(obj):
    """Redact every string inside a decoded JSON value (keys included)."""
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, list):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, dict):
        return {redact(k) if isinstance(k, str) else k: redact_obj(v) for k, v in obj.items()}
    return obj


def redact_jsonl(text: str) -> str:
    """Redact a JSON-lines stream line by line, keeping every JSON line valid JSON."""
    out = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("{"):
            try:
                out.append(json.dumps(redact_obj(json.loads(stripped)), ensure_ascii=False))
                continue
            except json.JSONDecodeError:
                pass
        out.append(redact(line))
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class BudgetExceeded(RuntimeError):
    """A harness safeguard would be exceeded by one more model call."""


@dataclass
class LedgerState:
    total_calls: int = 0
    total_estimated_api_equivalent_usd: float = 0.0
    calls_by_day: dict[str, int] = field(default_factory=dict)
    calls_by_status: dict[str, int] = field(default_factory=dict)


class UsageLedger:
    """Append-only-ish counters persisted atomically as JSON.

    Every invocation is counted, including failed ones, before the result is
    known (``reserve``) and settled afterwards (``settle``), so a crash between
    the two still leaves the call counted.
    """

    def __init__(
        self,
        path: Path,
        *,
        max_total_calls: int,
        max_total_usd: float | None = None,
        daily_call_limit: int | None = None,
        today: callable = lambda: dt.date.today().isoformat(),
    ) -> None:
        self.path = path
        self.max_total_calls = max_total_calls
        self.max_total_usd = max_total_usd
        self.daily_call_limit = daily_call_limit
        self._today = today
        self._lock = threading.RLock()  # parallel workers share one ledger
        self.state = self._load()

    def _load(self) -> LedgerState:
        if not self.path.exists():
            return LedgerState()
        data = json.loads(self.path.read_text())
        return LedgerState(**data)

    def _save(self) -> None:
        atomic_write_text(self.path, json.dumps(asdict(self.state), indent=2, sort_keys=True))

    def check(self) -> None:
        with self._lock:
            self._check()

    def _check(self) -> None:
        s = self.state
        if s.total_calls + 1 > self.max_total_calls:
            raise BudgetExceeded(
                f"max_total_calls={self.max_total_calls} reached ({s.total_calls} calls recorded)"
            )
        if self.max_total_usd is not None and s.total_estimated_api_equivalent_usd >= self.max_total_usd:
            raise BudgetExceeded(
                "max_total_estimated_api_equivalent_usd="
                f"{self.max_total_usd} reached ({s.total_estimated_api_equivalent_usd:.4f})"
            )
        today = self._today()
        if self.daily_call_limit is not None and s.calls_by_day.get(today, 0) + 1 > self.daily_call_limit:
            raise BudgetExceeded(f"daily_call_limit={self.daily_call_limit} reached for {today}")

    def reserve(self) -> None:
        """Check caps and count one call (atomically). Persisted before the call starts."""
        with self._lock:
            self._check()
            today = self._today()
            self.state.total_calls += 1
            self.state.calls_by_day[today] = self.state.calls_by_day.get(today, 0) + 1
            self._save()

    def settle(self, *, status: str, estimated_usd: float | None) -> None:
        with self._lock:
            self.state.calls_by_status[status] = self.state.calls_by_status.get(status, 0) + 1
            if estimated_usd is not None:
                self.state.total_estimated_api_equivalent_usd += float(estimated_usd)
            self._save()
