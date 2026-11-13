import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest  # noqa: E402

import rejector  # noqa: E402


def test_schema_missing_required_message():
    schema = {"type": "object", "required": ["a", "b"]}
    ok, value, err = rejector.check_output_schema(schema, '{"a": 1}')
    assert not ok and value is None
    assert err == "Missing required field: b"


def test_schema_nested_and_bool_is_not_integer():
    schema = {"type": "object",
              "properties": {"x": {"type": "array",
                                   "items": {"type": "integer"}}}}
    assert rejector.check_output_schema(schema, '{"x": [1, 2.0]}')[0]
    ok, _, err = rejector.check_output_schema(schema, '{"x": [1, true]}')
    assert not ok and "x[1]" in err


def test_schema_invalid_json():
    ok, _, err = rejector.check_output_schema({"type": "object"}, "{nope")
    assert not ok and err.startswith("Invalid JSON")


def test_cost_tracker_budget():
    c = rejector.CostTracker(1.0)
    rates = {"prompt_cost_per_1k": 0.0, "completion_cost_per_1k": 0.6}
    c.add(rates, 0, 1000)
    assert not c.exhausted()
    c.add(rates, 0, 1000)
    assert c.exhausted()
    s = c.summary()
    assert s["total"] == pytest.approx(1.2)
    assert s["budget_exceeded"] is True


def test_limiter_refuses_when_budget_spent():
    c = rejector.CostTracker(0.0)
    lim = rejector.RateLimiter(None, None, c)
    with pytest.raises(rejector.BudgetExceeded):
        lim.acquire(10)


def test_limiter_tpm_blocks_over_budget():
    lim = rejector.RateLimiter(None, 100, None)
    e = lim.acquire(60)
    lim.settle(e, 90)
    start = time.monotonic()
    result = {}

    import threading

    def go():
        result["entry"] = lim.acquire(20)
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(0.5)
    assert t.is_alive()  # 90 + 20 > 100 within the window
    assert time.monotonic() - start >= 0.5
