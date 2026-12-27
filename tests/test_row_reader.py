"""The walk over result rows says exactly what the grammar says of the whole value."""

import json
from collections.abc import Callable, Iterator
from typing import Any, cast

import pytest

from netlab_model import Refused
from netlab_model._grammar import supplied_value
from netlab_model._records import Entry, Place, Refusal, owned_value, producer_entry
from netlab_model._row_reader import exact_value, read_rows
from netlab_model._schema import Cells, child_field, expand, mapping, named_type
from netlab_model._time_results import diagnostic_null

RUNS = named_type("TimeRunResults")
RUN = expand(mapping(RUNS["item"]))
SCALARS: dict[str, object] = {
    "sha256": "sha256:" + "1" * 64,
    "time_amount": 1,
    "integer": 1,
    "number": 1,
    "flag": True,
}
DEEP = cast(object, json.loads("[" * 120 + "]" * 120))
WRONG: tuple[object, ...] = (None, True, -1, 0.5, "", "1/0", "a$b", "\ud800", [], {}, {"é": -1}, DEEP)


def example(spec: Cells, *, every: bool = True) -> Any:
    """A value with every field that the grammar declares, or with the required ones."""
    constructor = spec["con"]
    if constructor == "Record":
        fields = {name: child_field(spec, name) for name in mapping(spec["fields"])}
        return {
            name: example(field, every=every)
            for name, field in fields.items()
            if every or field.get("required")
        }
    if constructor == "Map":
        return {"a": example(expand(mapping(spec["value"])), every=every)}
    if constructor == "Seq":
        return [example(expand(mapping(spec["item"])), every=every)] * cast(int, spec.get("length", 1))
    if constructor == "Opaque":
        return {"kind": "a", "of": ["b", 1]}
    return cast(list[object], spec.get("allowed", [SCALARS.get(cast(str, spec["type"]), "a")]))[0]


def damaged(value: Any) -> Iterator[object]:
    """Copies of the value with one place changed, for each place and each way to change it."""
    yield from WRONG
    if isinstance(value, dict):
        record = cast(dict[str, Any], value)
        yield {**record, "nonsense": 1}
        for name, item in record.items():
            rest = {key: other for key, other in record.items() if key != name}
            yield rest
            yield {**rest, name + "s": item}
            if isinstance(item, dict):
                yield {
                    **rest,
                    **{f"{name}.{key}": inner for key, inner in cast(dict[str, Any], item).items()},
                }
            for other in damaged(item):
                yield {**record, name: other}
    elif isinstance(value, list):
        rows = cast(list[Any], value)
        yield tuple(rows)
        yield [*rows, rows[0]]
        for other in damaged(rows[0]):
            yield [other, *rows[1:]]


def outcome(read: Callable[[object], object], written: object) -> object:
    try:
        return read(written)
    except Refused as error:
        return error.refusals


def walked(written: object) -> object:
    return tuple(read_rows("results", "time_runs", RUNS, written, "rows", diagnostic_null))


def judged(written: object) -> object:
    issues: list[Refusal] = []
    document = producer_entry({"time_runs": written}, Place("rows"), issues, nullable=diagnostic_null)
    if issues:
        raise Refused(issues)
    entry = cast(dict[str, Entry], document.value)["time_runs"]
    return owned_value(exact_value(supplied_value("results", "time_runs", entry, RUNS), RUNS))


@pytest.mark.parametrize("field", mapping(RUN["fields"]))
def test_the_walk_agrees_with_the_grammar_at_every_position(field: str) -> None:
    run, right = example(RUN, every=False), example(child_field(RUN, field))
    whole = {**run, field: right}
    assert walked([whole]) == judged([whole])
    refused = 0
    for written in damaged(right):
        rows = [run, {**run, field: written}]
        said = outcome(judged, rows)
        assert outcome(walked, rows) == said
        refused += isinstance(cast(tuple[object, ...], said)[0], Refusal)
    assert refused > len(WRONG) / 2


def test_the_walk_agrees_with_the_grammar_about_the_rows() -> None:
    run = example(RUN, every=False)
    lists: list[object] = [run, (run,), [run, 1], [{**run, "nonsense": 1}], cast(object, [{}])]
    for written in (*WRONG, *lists):
        assert outcome(walked, written) == outcome(judged, written)
