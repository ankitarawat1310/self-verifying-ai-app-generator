import pytest

from svaga_orch.parsing import ParseError, extract_json, extract_rationale, parse_files


def test_extract_json_fenced_and_bare():
    assert extract_json('RATIONALE: x\n```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('noise {"a": {"b": "}"}} trailing') == {"a": {"b": "}"}}
    with pytest.raises(ParseError):
        extract_json("no json here")


def test_think_blocks_are_ignored():
    text = '<think>{"wrong": true}</think>RATIONALE: ok\n{"right": true}'
    assert extract_json(text) == {"right": True}
    assert extract_rationale(text) == "ok"


def test_parse_files_and_allowed_set():
    text = "RATIONALE: r\n\n### FILE: a/b.py\n```python\nx = 1\n```\n\n### FILE: c.ts\n```ts\nlet y = 2;\n```\n"
    files = parse_files(text, allowed={"a/b.py", "c.ts"})
    assert files == {"a/b.py": "x = 1\n", "c.ts": "let y = 2;\n"}
    with pytest.raises(ParseError, match="not asked for"):
        parse_files(text, allowed={"a/b.py"})
    with pytest.raises(ParseError, match="did not write"):
        parse_files(text, allowed={"a/b.py", "c.ts", "d.py"})


def test_parse_files_rejects_path_escape():
    with pytest.raises(ParseError, match="unsafe"):
        parse_files("### FILE: ../evil.py\n```python\nx\n```\n")
