"""An answers file that repeats a member name is refused at that member's path."""

import json
from pathlib import Path

import pytest
from test_answers_document import VERSIONS, static

import netlab_model as n


def _text() -> str:
    model, request, result = static()
    return json.dumps(n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS))


def _read(directory: Path, text: str) -> dict[str, object]:
    path = directory / "answers.json"
    path.write_text(text, encoding="utf-8")
    return n.read_answers(path)


def test_a_repeated_member_is_refused_at_its_path(tmp_path: Path) -> None:
    text = _text()
    assert _read(tmp_path, text) == json.loads(text)
    # The answer states q = 1/3 twice: on the answer itself and on its units report.
    assert text.count('"q": "1/3"') == 2
    first = text.index('"q": "1/3"')
    second = text.index('"q": "1/3"', first + 1)
    cases = [
        (text.replace('"schema": ', '"schema": "netlab-answers/10", "schema": ', 1), "/schema", "schema"),
        (text[:first] + '"q": "1/3", ' + text[first:], "/answers/0/q", "q"),
        (text[:second] + '"q": "1/3", ' + text[second:], "/answers/0/units_report/q", "q"),
    ]
    for document, path, member in cases:
        with pytest.raises(ValueError) as refused:
            _read(tmp_path, document)
        assert str(refused.value) == f"answers {path}: duplicate JSON member {member!r}"
