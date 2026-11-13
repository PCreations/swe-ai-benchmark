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


def test_render_template_multi_turn_with_tool_role():
    msgs = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U1"},
        {"role": "assistant", "content": "A1"},
        {"role": "tool", "content": "T1"},
    ]
    assert rj.render_template("chatml", msgs) == (
        "<|im_start|>system\nS<|im_end|>\n<|im_start|>user\nU1<|im_end|>\n"
        "<|im_start|>assistant\nA1<|im_end|>\n<|im_start|>tool\nT1<|im_end|>\n"
        "<|im_start|>assistant\n")
    assert rj.render_template("mistral", msgs) == (
        "[INST] S\n\nU1 [/INST] A1</s>[TOOL_RESULTS] T1 [/TOOL_RESULTS]")
    z = rj.render_template("zephyr", msgs)
    assert z.count("<|user|>") == 1 and "<|tool|>\nT1</s>" in z
    l3 = rj.render_template("llama3", msgs)
    assert "<|start_header_id|>ipython<|end_header_id|>\n\nT1<|eot_id|>" in l3


def test_parse_text_tool_calls():
    text = ('x <tool_call>\n{"name": "a", "arguments": {"k": 1}}\n</tool_call>'
            '<tool_call>not json</tool_call>')
    calls = rj.parse_text_tool_calls(text, 2)
    assert calls[0] == {"id": "call_2_1", "name": "a", "arguments": {"k": 1}}
    assert calls[1]["name"] is None
    assert rj.parse_text_tool_calls("plain answer", 1) == []


def test_execute_tool_handlers():
    tools = rj.build_tools([
        {"name": "e", "parameters": {"type": "object", "properties": {}}, "handler": {"type": "echo"}},
        {"name": "m", "parameters": {"type": "object", "properties": {"k": {}}, "required": ["k"]},
         "handler": {"type": "static_map", "mapping": {"a": 1}}},
    ])
    assert rj.execute_tool(tools, "e", {"x": 1}) == '{"x": 1}'
    assert rj.execute_tool(tools, "m", {"k": "a"}) == "1"
    assert rj.execute_tool(tools, "m", {"k": "b"}) == "NOT_FOUND"
    assert rj.execute_tool(tools, "zz", {}).startswith("ERROR:")
