"""Refuse each `disabled` input as an undeclared field at its own place, through the model doors."""

from pathlib import Path
from typing import TypedDict, cast

import pytest
import yaml

from netlab_model import Refused, build_model, read_model
from netlab_model._records import Index, KeyPath


class DisabledCase(TypedDict):
    id: str
    model: dict[str, object]


def cases(name: str) -> list[DisabledCase]:
    path = Path(__file__).parent / "data" / name
    return cast(list[DisabledCase], yaml.safe_load(path.read_text()))


def _disabled_paths(value: object, path: KeyPath = ()) -> set[KeyPath]:
    if isinstance(value, dict):
        return {
            disabled
            for key, child in cast(dict[str, object], value).items()
            for disabled in ({(*path, key)} if key == "disabled" else _disabled_paths(child, (*path, key)))
        }
    if isinstance(value, list):
        return {
            disabled
            for rank, child in enumerate(cast(list[object], value))
            for disabled in _disabled_paths(child, (*path, Index(rank)))
        }
    return set()


def _refuse_disabled(records: dict[str, object], files: bool, path: Path) -> None:
    with pytest.raises(Refused) as error:
        if files:
            path.write_text(yaml.safe_dump(records, sort_keys=False))
            read_model(path)
        else:
            build_model(records)
    expected = _disabled_paths(records)
    assert expected
    issues = [issue for issue in error.value.refusals if "'disabled'" in issue.message]
    assert issues
    for issue in issues:
        assert issue.rule == "unknown-key"
        assert "undeclared" in issue.message and "drain" not in issue.message
        assert {place.key_path for place in issue.places} <= expected


_sources = cases("disabled-provenance-models.yaml")
_primary = cases("disabled-primary-models.yaml")


@pytest.mark.parametrize("case", _sources, ids=[case["id"] for case in _sources])
@pytest.mark.parametrize("files", [False, True], ids=["records", "file"])
def test_disabled_sources_refuse_as_undeclared(case: DisabledCase, files: bool, tmp_path: Path) -> None:
    _refuse_disabled(case["model"], files, tmp_path / "model.yaml")


@pytest.mark.parametrize("case", _primary, ids=[case["id"] for case in _primary])
@pytest.mark.parametrize("files", [False, True], ids=["records", "file"])
def test_disabled_primary_declarations_refuse_as_undeclared(
    case: DisabledCase, files: bool, tmp_path: Path
) -> None:
    _refuse_disabled(case["model"], files, tmp_path / "model.yaml")


def _chain(names: list[str], kind: str, mask: int, root_fields: dict[str, object]) -> dict[str, object]:
    child: dict[str, object] = {}
    for depth, name in reversed(list(enumerate(names))):
        record = root_fields.copy() if depth == 0 else {}
        if mask & (1 << depth):
            record["disabled"] = True
        elif depth % 2:
            record["disabled"] = False
        if child:
            record[kind] = child
        elif kind == "links":
            record["capacity"] = 10
        child = {name: record}
    return child


def _records(levels: int, with_rules: bool) -> dict[str, object]:
    nodes: dict[str, object] = {"spare": {}, "z": {}}
    links: dict[str, object] = {"other": {"ends": ["spare", "z"], "capacity": 10}}
    for mask in range(1 << levels):
        node_names = [f"site-{mask}", *(f"node-{i}" for i in range(1, levels))]
        nodes.update(_chain(node_names, "nodes", mask, {}))
        names = [f"link-{mask}", *(f"part-{i}" for i in range(1, levels))]
        links.update(
            _chain(names, "links", mask ^ ((1 << levels) - 1), {"ends": ["/".join(node_names), "z"]})
        )
    model: dict[str, object] = {"network": {"nodes": nodes, "links": links}}
    if with_rules:
        model["rules"] = [
            {"nodes": "spare", "set": {"disabled": False}},
            {"links": "other", "set": {"disabled": True}},
        ]
    return model


@pytest.mark.parametrize("levels", range(2, 7))
@pytest.mark.parametrize("with_rules", [False, True], ids=["direct", "unrelated-rules"])
def test_disabled_ancestor_chains_refuse_as_undeclared(levels: int, with_rules: bool, tmp_path: Path) -> None:
    _refuse_disabled(_records(levels, with_rules), False, tmp_path / "model.yaml")
