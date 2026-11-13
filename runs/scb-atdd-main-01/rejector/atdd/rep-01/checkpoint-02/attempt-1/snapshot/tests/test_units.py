import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("rejector", Path(__file__).resolve().parents[1] / "rejector.py")
rj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rj)


def test_letter_extract_forms():
    cases = {
        "A": "A", "(C)": "C", "D) because": "D", "Answer: B": "B",
        "The answer is B) Paris": "B", "answer is (d)": None, "nothing": None,
    }
    for text, want in cases.items():
        assert rj.extract(text, "letter") == want, text


def test_first_number_extract():
    assert rj.extract("Score: 7.5 out of 10", "first_number") == "7.5"
    assert rj.extract("I give it 3, maybe 9", "first_number") == "3"
    assert rj.extract("none", "first_number") is None


def test_script_eval_nested_response_and_exit_code():
    ev = {"type": "script", "command_template": "{test_code}", "success_exit_code": 0}
    row = {"test_code": "test '{__response__}' = 'hi'"}
    assert rj.evaluate(ev, "hi", row)[0] is True
    assert rj.evaluate(ev, "no", row)[0] is False
