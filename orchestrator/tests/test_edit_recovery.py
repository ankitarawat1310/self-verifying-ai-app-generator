import pytest

from svaga_orch.agents import AgentError, _ask, apply_edits
from svaga_orch.llm import ScriptedLLM
from svaga_orch.parsing import ParseError, parse_files

SOURCE = "def test_one():\n    assert False\ndef test_two():\n    assert False\n"
def answer(source):
    return "### FILE: tests/test_ui_smoke.py\n```python\n" + source + "```\n"
EDIT = "### EDIT: tests/test_ui_smoke.py\n<<<<<<< SEARCH\n    assert False\n=======\n    assert True\n>>>>>>> REPLACE\n"

def validate(text, out):
    files = parse_files(text)
    if "assert False" in files["tests/test_ui_smoke.py"]:
        raise ParseError("original behavior check failed")
    out.files = files

def test_final_ambiguous_edit_gets_one_complete_file_recovery():
    llm = ScriptedLLM({"test_writer": [answer(SOURCE), answer(SOURCE), EDIT, answer(SOURCE.replace("False", "True"))]})
    out = _ask(llm, "test_writer", "", "", validate, edits=True)
    assert out.attempts == 4
    prompt = llm.prompts["test_writer"][-1]
    assert "Return complete corrected files" in prompt
    assert "original behavior check failed" in prompt
    assert "def test_two" in out.files["tests/test_ui_smoke.py"]

def test_replacement_must_still_pass_and_budget_is_bounded():
    llm = ScriptedLLM({"test_writer": [answer(SOURCE), answer(SOURCE), EDIT, answer(SOURCE)]})
    with pytest.raises(AgentError, match="failed after 4 attempts"):
        _ask(llm, "test_writer", "", "", validate, edits=True)
    assert llm.calls["test_writer"] == 4

def test_regular_validation_failure_gets_no_extra_attempt():
    llm = ScriptedLLM({"test_writer": [answer(SOURCE)] * 3})
    with pytest.raises(AgentError, match="failed after 3 attempts"):
        _ask(llm, "test_writer", "", "", validate, edits=True)

def test_ambiguous_edit_remains_rejected():
    with pytest.raises(ParseError, match="appears 2 times"):
        apply_edits(answer(SOURCE), EDIT)
