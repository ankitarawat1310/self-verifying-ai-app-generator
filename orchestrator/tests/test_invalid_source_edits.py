import pytest

from svaga_orch.agents import _ask, _check_python, apply_edits
from svaga_orch.llm import ScriptedLLM
from svaga_orch.parsing import ParseError, parse_files

BAD = """### FILE: backend/app/repository.py
```python
def update_item(id, data):
    return (id, **data)
```
"""
EDIT = """### EDIT: backend/app/repository.py
```python
def update_item(id, data):
    return {**data, 'id': id}
```
"""
GOOD = EDIT.replace("### EDIT:", "### FILE:")


def test_function_edit_on_invalid_source_gives_actionable_feedback():
    with pytest.raises(ParseError, match="Return complete corrected files"):
        apply_edits(BAD, EDIT)


def test_invalid_source_edit_does_not_abort_remaining_retry():
    llm = ScriptedLLM({"database_agent": [BAD, EDIT, GOOD]})

    def validate(text, out):
        out.files = parse_files(text)
        _check_python(out.files)

    result = _ask(llm, "database_agent", "", "", validate, edits=True)
    assert result.attempts == 3
    assert len(result.rejections) == 2
    assert "Return complete corrected files" in llm.prompts["database_agent"][2]
    assert "return {**data, 'id': id}" in result.files["backend/app/repository.py"]


def test_search_replace_can_fix_invalid_python():
    answer = apply_edits(BAD, """### EDIT: backend/app/repository.py
<<<<<<< SEARCH
    return (id, **data)
=======
    return {**data, 'id': id}
>>>>>>> REPLACE
""")
    assert answer is not None
    _check_python(parse_files(answer))
