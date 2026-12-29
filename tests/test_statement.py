"""Classify the pinned statement examples, alone and with their companions."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import NotRequired, TypedDict, cast

import pytest
import yaml
from _composition_inputs import compose_files, compose_records
from _unwritten_states import check_unwritten_states

from netlab_model import (
    BoundTable,
    Column,
    CoordinateKind,
    Model,
    NumericColumn,
    Place,
    RecordValue,
    Refused,
    Relation,
    ask,
    build_model,
    read_model,
    write_model,
)
from netlab_model._records import value_key

_DATA = Path(__file__).parent / "data"
_ROOT = _DATA / "statement"
_LADDER_FILES = {"ladder.yaml", "ladder-library.yaml"}


class Case(TypedDict):
    inputs: list[str]
    rows: dict[str, list[str]] | None
    refused: NotRequired[bool]
    refusals: list[tuple[str, str, str, str, str | None, list[tuple[str, int, int]]]]


_CASES = [cast(Case, json.loads(line)) for line in (_DATA / "statement-sweep.jsonl").read_text().splitlines()]


def _identities(model: Model) -> dict[str, list[str]]:
    return {
        kind: [model.links.identity(row) for row in range(len(table))]
        if kind == "links"
        else list(table.addresses)
        for kind, table in model.tables().items()
        if len(table)
    }


def model_shape(model: Model, marks: str) -> object:
    def place(code: int) -> object:
        if code < 0 or marks == "none":
            return None
        origin = model.place(code)
        return origin if marks == "full" else origin.key_path

    def cells(column: Column, count: int, place_values: bool = False) -> object:
        return (
            column.path.tolist() if isinstance(column, NumericColumn) else None,
            tuple(
                (
                    int(state),
                    place(int(column.place[row])),
                    place(cast(int, value)) if place_values else value_key(cast(RecordValue, value)),
                )
                for row, (state, value) in enumerate(
                    zip(column.state, column.decode(range(count)), strict=True)
                )
            ),
        )

    def relation(column: Relation, count: int) -> object:
        items: list[object] = []
        for row in range(count):
            code = int(column.places[row])
            bundle = (
                ()
                if code < 0 or marks == "none"
                else tuple(dict.fromkeys(place(p) for p in column.pool[code]))
            )
            targets = column.targets_at(row).tolist()
            shown = [place(int(target)) for target in targets] if column.target_kind == "places" else targets
            items.append((int(column.state[row]), shown, bundle))
        return column.target_kind, items

    shape: dict[str, object] = {}
    for kind, table in model.tables().items():
        coords = table.coordinates
        coordinates: list[object] = []
        for row, values in enumerate(coords.coord):
            family = table.families[int(coords.family[row])]
            coordinates.append(
                (
                    family,
                    tuple(int(rank) for rank in coords.coord_rank[row]),
                    tuple(
                        (
                            int(tag),
                            coords.exact[(row, axis)]
                            if tag == CoordinateKind.EXACT
                            else coords.pool[int(code)]
                            if tag == CoordinateKind.NAME
                            else int(code),
                        )
                        for axis, (tag, code) in enumerate(zip(coords.coord_kind[row], values, strict=True))
                    ),
                )
            )
        columns = table._columns  # pyright: ignore[reportPrivateUsage]
        effective = table._effective  # pyright: ignore[reportPrivateUsage]
        relations = table._relations  # pyright: ignore[reportPrivateUsage]
        shape[kind] = (
            tuple(table.addresses),
            coordinates,
            {
                key: cells(column, len(table), key in {"place", "record_place"})
                for key, column in columns.items()
            },
            {
                key: (
                    read.source.tolist(),
                    read.source_kind.tolist(),
                    cells(read.value, len(table)),
                    relation(read.places, len(table)),
                )
                for key, read in effective.items()
            },
            {key: relation(column, len(table)) for key, column in relations.items()},
        )
    return shape


def test_statement_inventory() -> None:
    singles = [case["inputs"][0] for case in _CASES if len(case["inputs"]) == 1]
    assert sorted([*singles, *_LADDER_FILES]) == sorted(path.name for path in _ROOT.glob("*.yaml"))


def test_keyed_tag_keeps_the_family_map_place_in_the_copies_example() -> None:
    model = read_model(_ROOT / "s-copies.yaml")
    row = int(model.physical.rows(["path[north][a][2]"])[0])
    for field, value, line, column in (
        ("attrs", {"site": "north", "spare": True}, 7, 149),
        ("attrs.site", "north", 7, 149),
        ("attrs.spare", True, 8, 38),
    ):
        cell = model.physical.column(field)
        place = model.place(int(cell.place[row]))
        assert cell.value_at(row) == value
        assert (place.line, place.column) == (line, column)


def test_ladder_with_its_library(tmp_path: Path) -> None:
    path, library = _ROOT / "ladder.yaml", _ROOT / "ladder-library.yaml"
    model = read_model(path, libraries=[library])
    assert {kind: len(table) for kind, table in model.tables().items()} == {
        "nodes": 65,
        "links": 119,
        "link_members": 26,
        "physical": 14,
        "domains": 13,
        "demands": 11,
        "maintenance": 0,
        "campaigns": 0,
        "health": 0,
        "failures": 10,
        "questions": 17,
        "components": 7,
        "results": 3,
    }
    document = cast(Mapping[str, object], yaml.safe_load(path.read_text()))
    definitions = cast(Mapping[str, object], yaml.safe_load(library.read_text()))
    assert model == build_model(document, libraries=[definitions])
    written = tmp_path / "written.yaml"
    written.write_text(write_model(model))
    assert model == read_model(written)


def test_ladder_given_table() -> None:
    model = read_model(_ROOT / "ladder.yaml", libraries=[_ROOT / "ladder-library.yaml"])
    request = ask(model, "given-tables")
    table = request.forwarding
    assert request.solver == "netgraph"
    assert isinstance(table, BoundTable)
    assert table.name == "tables-b"
    edge_names = [f"DC1/bldg[1]/edge[{i}]" for i in (1, 2)]
    members = (
        [f"DC1/bldg[{b}]/pod[{i}]" for b in (1, 2) for i in range(1, 5)]
        + [f"DC1/bldg[{b}]/spine[{i}]" for b in (1, 2) for i in range(1, 5)]
        + edge_names
    )
    keys = [key for key in table.keys if model.nodes.addresses[key.destination] == "DC3"]
    assert set(members) <= set(model.nodes.address([key.node for key in keys]))
    longhaul = int(model.domains.rows(["longhaul"])[0])
    hops = [key for key in keys if key.domain == longhaul and model.nodes.addresses[key.node] in edge_names]
    assert model.nodes.address([key.node for key in hops]) == edge_names
    for key in hops:
        assert model.links.address(key.hops) == ["dc1-pop1/edge"]
        assert key.onward == ((int(model.nodes.rows(["PoP1"])[0]), key.domain),)


@pytest.mark.parametrize("case", _CASES, ids=["+".join(case["inputs"]) for case in _CASES])
def test_statement_sweep(case: Case) -> None:
    paths = [_ROOT / name for name in case["inputs"]]
    if case["rows"] is not None:
        model = compose_files(paths)
        assert _identities(model) == case["rows"]
        check_unwritten_states(model)
        return
    with pytest.raises(Refused) as error:
        compose_files(paths)
    for refusal, (kind, citation, rule, message, missing_rule, places) in zip(
        error.value.refusals, case["refusals"], strict=True
    ):
        assert citation
        assert (refusal.rule, refusal.message, refusal.missing_rule) == (rule, message, missing_rule)
        assert [[Path(place.source).name, place.line, place.column] for place in refusal.places] == places
        assert kind == ("missing-rule" if missing_rule is not None else "text")


def test_unspecified_placement_demands_are_deferred_until_ask() -> None:
    path = _ROOT / "f-several.yaml"
    model = read_model(path)
    assert model.questions.address(range(2)) == ["drawn", "exact"]
    for name, line in [("drawn", 14), ("exact", 13)]:
        with pytest.raises(Refused) as error:
            ask(model, name)
        (refusal,) = error.value.refusals
        assert refusal.rule == "presence"
        assert "demands: '**'" in refusal.message
        assert refusal.elements == (name,)
        assert refusal.places == (Place(str(path), line, 10, ("questions", name)),)


def test_separate_file_overlay_keeps_member_bindings_and_places() -> None:
    # The zip makes (north, a), (north, b), (south, b). The overlay reaches the
    # two north rows and reads each row's own $h (a and b), so their rails use
    # feed[a] and feed[b]. South gets no segments. The source is the overlay's segments key.
    base = _ROOT / "s-overlay.yaml"
    overlay = _ROOT / "s-overlay-2.yaml"
    first = read_model(base)
    model = compose_files([base, overlay])
    physical = model.physical
    rows = physical.rows(["long[north][a]/rail", "long[north][b]/rail", "long[south][b]/rail"])
    assert rows.tolist() == first.physical.rows(physical.address(rows)).tolist()
    relation = physical.relation("segments")
    assert [physical.address(relation.targets_at(int(row))) for row in rows] == [
        ["feed[a]"],
        ["feed[b]"],
        [],
    ]
    for row in rows[:2]:
        (place,) = relation.pool[relation.places.item(row)]
        assert model.place(place) == Place(
            str(overlay), 3, 50, ("physical", "long[north][*]", "physical", "rail", "segments")
        )


@pytest.mark.parametrize(
    "case",
    [case for case in _CASES if case["rows"] is not None or case.get("refused")],
    ids=["+".join(case["inputs"]) for case in _CASES if case["rows"] is not None or case.get("refused")],
)
def test_same_statement_model_from_documents_and_written_text(tmp_path: Path, case: Case) -> None:
    paths = [_ROOT / name for name in case["inputs"]]
    documents = [cast(Mapping[str, object], yaml.safe_load(path.read_text())) for path in paths]
    if case.get("refused"):
        with pytest.raises(Refused) as files:
            compose_files(paths)
        with pytest.raises(Refused) as records:
            compose_records(*documents)

        def issues(error: Refused) -> set[tuple[str, str, tuple[object, ...]]]:
            return {
                (issue.rule, issue.message, tuple(p.key_path for p in issue.places))
                for issue in error.refusals
            }

        assert issues(files.value) == issues(records.value)
        return
    model = compose_files(paths)
    from_records = compose_records(*documents)
    out = tmp_path / "written.yaml"
    assert model == from_records
    assert model_shape(model, "keypath") == model_shape(from_records, "keypath")
    for original in (model, from_records):
        out.write_text(write_model(original))
        from_written = read_model(out)
        assert model == from_written
        assert model_shape(model, "none") == model_shape(from_written, "none")
