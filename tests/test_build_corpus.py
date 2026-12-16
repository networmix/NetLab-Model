"""Check the model and full ordered refusals on case documents and deterministic edits."""

import json
from collections.abc import Iterator
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from _stored_values import StoredValues

import netlab_model as n

_DATA = Path(__file__).parent / "data"
_SECTIONS = {"physical", "network", "rules", "failures", "demands", "domains"}


def _invalid_records() -> dict[str, dict[str, Any]]:
    """Producer inputs that cannot be obtained from a successfully read Document."""
    deep: Any = "x"
    for _ in range(96):
        deep = {"k": deep}
    return {
        "A10-twin-a-null-has-no-form": {
            "network": {"nodes": {"a": {}}},
            "domains": {"d": {"nodes": ["a"], "attrs": {"te": {"placement": None}}}},
        },
        "N7-a-null": {"network": {"nodes": {"a": {"attrs": {"k": None}}}}},
        "cell-a-value-nested-deeper-than-the-reader-takes": {
            "network": {"nodes": {"a": {"attrs": {"t": deep}}}}
        },
        "cell-a-number-not-finite-is-refused": {
            "network": {
                "nodes": {"a": {}, "b": {}},
                "links": {"l": {"ends": ["a", "b"], "capacity": float("inf")}},
            }
        },
        "cell-a-number-not-finite-is-refused-in-a-tag-too": {
            "network": {"nodes": {"a": {"attrs": {"w": float("nan")}}}}
        },
    }


_INVALID = _invalid_records()


def _strings(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    if isinstance(value, dict):
        for key, item in cast(dict[str, Any], value).items():
            if path or key in _SECTIONS:
                yield from _strings(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(cast(list[Any], value)):
            yield from _strings(item, (*path, index))
    elif isinstance(value, str) and path and path[0] in _SECTIONS:
        yield path


def variants(document: Any) -> Iterator[tuple[str, Any]]:
    yield "original", document
    paths = list(_strings(document))
    for path in paths[:: max(1, len(paths) // 2)][:2]:
        edited = deepcopy(document)
        parent = edited
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] += "-zz"
        yield f"rename {'/'.join(map(str, path))}", edited
    if not isinstance(document, dict):
        return
    body = cast(dict[str, Any], document)
    physical = body.get("physical")
    if isinstance(physical, dict) and physical:
        name = min(cast(dict[str, Any], physical))
        edited = deepcopy(body)
        del edited["physical"][name]
        yield f"drop physical/{name}", edited
    rules = body.get("rules")
    if isinstance(rules, list) and len(cast(list[Any], rules)) > 1:
        yield "reverse rules", {**body, "rules": list(reversed(cast(list[Any], rules)))}


def _refusals(error: n.Refused) -> list[object]:
    return [
        (r.rule, r.message, [repr(p) for p in r.places], r.elements, r.missing_rule) for r in error.refusals
    ]


def written_digest(model: n.Model) -> str:
    written = n.write_model(model).encode()
    result = "sha256:" + sha256(written).hexdigest()
    assert model._answer_document_digest() == result  # pyright: ignore[reportPrivateUsage]
    return result


def _outcome(document: Any, libraries: list[Any]) -> tuple[object, ...]:
    try:
        model = n.build_model(document, libraries=libraries)
    except n.Refused as error:
        return "refused", _refusals(error)
    values = StoredValues().value(model)
    try:
        view = n.view_digest(model)
    except n.Refused as error:
        view = _refusals(error)
    return "built", values, view, written_digest(model)


def _checksum(outcome: tuple[object, ...]) -> str:
    return f"{outcome[0]} {sha256(json.dumps(outcome).encode()).hexdigest()}"


def outcomes(case: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """Keep the original reader's coordinates and check the producer variants separately."""
    try:
        source, *definitions = [
            n.read_document(text, name=f"input-{i}.yaml") for i, text in enumerate(case["docs"])
        ]
    except n.Refused as error:
        yield "source", _checksum(("unreadable", _refusals(error)))
        if case["id"] not in _INVALID:
            return
        first, libraries = _INVALID[case["id"]], []
    else:
        libraries = [item.data() for item in definitions]
        yield "source", _checksum(_outcome(source, libraries))
        first = source.data()
    for label, document in variants(first):
        yield label, _checksum(_outcome(document, libraries))


def test_duplicate_key_cannot_turn_into_one_declaration() -> None:
    text = "network:\n  nodes:\n    a: {}\n    a: {}\n"
    issue = (
        "duplicate-key",
        "duplicate YAML key 'a'",
        [repr(n.Place("input-0.yaml", line, 8, ("network", "nodes", "a"))) for line in (3, 4)],
        (),
        None,
    )
    assert list(outcomes({"id": "duplicate", "docs": [text]})) == [
        ("source", _checksum(("unreadable", [issue])))
    ]
    assert next(outcomes({"id": "single", "docs": [text.removesuffix("    a: {}\n")]}))[1].startswith(
        "built "
    )


def _cases() -> Iterator[tuple[str, dict[str, Any]]]:
    for source in sorted(_DATA.glob("cases-*.yaml")):
        for case in yaml.safe_load(source.read_text())["cases"]:
            if case.get("docs"):
                yield f"{source.stem}/{case['id']}", case


_CASES = list(_cases())
_EXPECTED: dict[str, list[str]] = json.loads((_DATA / "build-outcomes.json").read_text())


def test_complete_corpus() -> None:
    assert len(_CASES) == len(_EXPECTED) > 0
    assert {name for name, _ in _CASES} == _EXPECTED.keys()
    assert sum(len(group) - 1 for group in _EXPECTED.values()) == 5115


@pytest.mark.parametrize(("name", "case"), _CASES, ids=[name for name, _ in _CASES])
def test_build_outcomes(name: str, case: dict[str, Any]) -> None:
    for (label, actual), expected in zip(outcomes(case), _EXPECTED[name], strict=True):
        assert actual == expected, label
