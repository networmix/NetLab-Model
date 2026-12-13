"""Check when adding a document changes the agreement of domain rosters."""

from pathlib import Path
from typing import Literal

import pytest
import yaml
from _composition_inputs import compose_files, compose_records

from netlab_model import Model, Refused, read_model, write_model

Target = Literal["nodes", "links", "physical", "domains"]
Route = Literal["files", "records"]
Document = dict[str, object]


def _entities(kind: Target) -> Document:
    if kind == "links":
        return {
            "network": {
                "nodes": {"p": {}, "q": {}, "r": {}},
                "links": {
                    "a": {"ends": ["p", "q"], "capacity": 10},
                    "b": {"ends": ["q", "r"], "capacity": 10},
                },
            },
        }
    records: dict[str, object] = {"a": {}, "b": {}}
    return {"network": {kind: records}} if kind == "nodes" else {kind: records}


def _retire(kind: Target, member: str) -> Document:
    records = {member: {"attrs": {"retired": True}}}
    return {"network": {kind: records}} if kind in {"nodes", "links"} else {kind: records}


def _domain(kind: Target, selection: object) -> Document:
    return {"domains": {"D": {kind: selection}}}


def _build(route: Route, directory: Path, stem: str, *documents: Document) -> Model:
    if route == "records":
        return compose_records(*documents)
    paths: list[Path] = []
    for index, doc in enumerate(documents):
        path = directory / f"{stem}-{index}.yaml"
        path.write_text(yaml.safe_dump(doc), encoding="utf-8")
        paths.append(path)
    return compose_files(paths)


@pytest.mark.parametrize("kind", ("nodes", "links", "physical", "domains"))
@pytest.mark.parametrize("route", ("files", "records"))
@pytest.mark.parametrize("reverse", (False, True))
def test_empty_domain_union_contribution_is_a_named_partition_exception(
    kind: Target, route: Route, reverse: bool, tmp_path: Path
) -> None:
    base = _entities(kind)
    live_a = {kind: "a", "match": {"attrs.retired": {"exists": False}}}
    separate = (_domain(kind, live_a), _domain(kind, "b"))
    order = separate[::-1] if reverse else separate
    grouped = _domain(kind, [live_a, "b"])
    a = _build(route, tmp_path, "separate", base, *order)
    b = _build(route, tmp_path, "grouped", base, grouped)
    assert a == b
    for index, model in enumerate((a, b)):
        targets = model.domains.relation(kind).targets
        assert model.tables()[kind].address(targets) == ["a", "b"]
        output = tmp_path / f"written-{index}.yaml"
        output.write_text(write_model(model), encoding="utf-8")
        assert read_model(output) == a

    # Adding a document that leaves both contributions populated preserves equality.
    benign = _retire(kind, "b")
    assert _build(route, tmp_path, "separate-benign", base, *order, benign) == _build(
        route, tmp_path, "grouped-benign", base, grouped, benign
    )

    # E43 checks a contribution by itself. The corresponding list item is part
    # of one still-populated contribution, so the grouped spelling still reads.
    later = _retire(kind, "a")
    with pytest.raises(Refused) as error:
        _build(route, tmp_path, "separate-later", base, *order, later)
    (refusal,) = error.value.refusals
    assert refusal.rule == "selection-finds-nothing"
    (place,) = refusal.places
    position = 2 if reverse else 1
    expected_source = (
        str(tmp_path / f"separate-later-{position}.yaml") if route == "files" else f"<records#{position + 1}>"
    )
    assert place.source == expected_source
    assert place.key_path == ("domains", "D", kind)
    grouped_later = _build(route, tmp_path, "grouped-later", base, grouped, later)
    targets = grouped_later.domains.relation(kind).targets
    assert grouped_later.tables()[kind].address(targets) == ["b"]
