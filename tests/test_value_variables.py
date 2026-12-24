"""Every value of a model may be a variable, so any of them can be an axis of a study."""

import re
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

import netlab_model as n

_LANGUAGE = Path(__file__).parents[1] / "docs" / "language.md"
Keys = tuple[str | int, ...]


def _documents() -> Iterator[tuple[str, dict[str, Any]]]:
    """The model files of the language guide that build alone."""
    for block in re.findall(r"```yaml\n(.*?)```", _LANGUAGE.read_text(encoding="utf-8"), flags=re.S):
        document = yaml.safe_load(block)
        try:
            n.build_model(document)
        except n.Refused:
            continue  # The guide shows a refusal, or a file that needs a library.
        yield block.split("\n", 1)[0].removeprefix("# "), document


_DOCUMENTS = dict(_documents())


def _values(value: Any, path: Keys = ()) -> Iterator[tuple[Keys, Any]]:
    """Everything below a named record: scalars, lists and maps, except what already reads a variable."""
    items: Any = ()
    text = repr(value)
    if isinstance(value, dict):
        items = cast(dict[str, Any], value).items()
    elif isinstance(value, list):
        items = enumerate(cast(list[Any], value))
    for key, item in items:
        yield from _values(item, (*path, key))
    if len(path) >= 3 and path[0] != "vars" and "$" not in text:
        yield path, value


def _with_variable(document: dict[str, Any], path: Keys, value: Any) -> dict[str, Any]:
    changed = deepcopy(document)
    parent: Any = changed
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = "$tested"
    changed["vars"] = {**changed.get("vars", {}), "tested": deepcopy(value)}
    return changed


def _reading(document: dict[str, Any]) -> tuple[str, list[object]]:
    """The model's view, and what each question asks of the solver or why it is refused."""
    model = n.build_model(document)
    asked: list[object] = []
    for name in model.questions.addresses:
        try:
            request = n.ask(model, name)
        except n.Refused as error:
            asked.append((name, [(issue.rule, issue.elements) for issue in error.refusals]))
            continue
        except n.MissingInput as error:
            asked.append((name, str(error)))
            continue
        asked.append(
            (
                name,
                [
                    (s.name, s.kind, s.cases.causes, s.cases.chances, s.cases.occurrences, s.demand_factors)
                    for s in request.studies
                ],
                (request.max_loss, request.max_loss_ratio, request.max_excused, request.max_utilization),
                (request.delay_bounds, request.delay_percentile),
                [(m.routing, m.admission, dict(m.options)) for m in request.forwarding_models],
                request.time,
            )
        )
    return n.view_digest(model), asked


@pytest.mark.parametrize("name", _DOCUMENTS)
def test_a_variable_in_place_of_any_value_gives_the_same_reading(name: str) -> None:
    document = _DOCUMENTS[name]
    expected = _reading(document)
    for path, value in _values(document):
        assert _reading(_with_variable(document, path, value)) == expected, path
        if any(str(key).startswith("attrs") for key in path):
            continue  # An attribute takes any value.
        # A value that no field takes must be noticed, or the comparison above proves nothing.
        try:
            changed = _reading(_with_variable(document, path, {"no-such-form": [1]}))
        except n.Refused:
            continue
        assert changed != expected, path


def test_the_guide_covers_the_newer_fields() -> None:
    keys = {
        key
        for document in _DOCUMENTS.values()
        for path, _ in _values(document)
        for key in path
        if isinstance(key, str)
    }
    assert keys >= {"sigma", "mean", "traffic_matrix", "headroom", "max_loss_ratio", "limit"}
    assert keys >= {"max_loss", "max_excused", "finish_by", "select", "physical"}
    assert keys >= {"min_up", "min_passing", "for", "hold", "phases", "after", "drain", "effect"}
    assert keys >= {"max_unavailable", "counts", "respect_limits", "order", "windows", "period", "gate"}
    assert keys >= {"rate", "events", "duration", "time_to_failure", "time_to_repair", "probability"}
