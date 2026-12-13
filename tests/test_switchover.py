"""A tunnel head's reaction is a stated node fact, not a replay rule."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from netlab_model import Model, Refused, ask, build_model, load_model, read_model, save_model, write_model


def _document() -> dict[str, Any]:
    return {
        "network": {
            "nodes": {
                "target": {},
                "other": {"switchover": False},
                "site": {"nodes": {"relay": {}}},
                "head": {"switchover": True},
            },
            "links": {
                "direct": {"ends": ["head", "target"], "capacity": 10},
                "via": {"ends": ["head", "other"], "capacity": 10},
                "end": {"ends": ["other", "target"], "capacity": 10},
            },
        },
        "domains": {
            "core": {
                "nodes": "**",
                "meshes": {"m": {"demands": "d", "routing": "centralized_te", "count": 2}},
            }
        },
        "demands": {"d": {"source": "head", "destination": "target", "rate": 10}},
        "failures": {"cut": {"links": "direct"}},
        "questions": {
            "base": {"type": "placement", "demands": "d"},
            "fit": {
                "type": "placement",
                "demands": "d",
                "forwarding": {"from": "base"},
                "failures": ["cut"],
            },
        },
    }


def _inputs(tmp_path: Path, document: dict[str, Any]) -> tuple[Callable[[], Model], Callable[[], Model]]:
    path = tmp_path / "model.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return lambda: read_model(path), lambda: build_model(document)


def test_written_flags_survive_model_io(tmp_path: Path) -> None:
    document = _document()
    for make_model in _inputs(tmp_path, document):
        model = make_model()
        stored = tmp_path / "model.stored"
        save_model(model, stored)
        loaded = load_model(stored)
        assert loaded == model
        assert write_model(loaded) == write_model(model)
        assert loaded.nodes.column("switchover").decode((0, 1)) == [True, False]

        written = tmp_path / "written.yaml"
        text = write_model(loaded)
        nodes = yaml.safe_load(text)["network"]["nodes"]
        assert nodes == document["network"]["nodes"]
        assert nodes["head"]["switchover"] is True
        assert nodes["other"]["switchover"] is False
        written.write_text(text, encoding="utf-8")
        assert read_model(written) == model


def test_mesh_requests_carry_the_same_flags_in_model_row_order(tmp_path: Path) -> None:
    from_file, from_code = _inputs(tmp_path, _document())
    requests = ask(from_file(), "fit"), ask(from_code(), "fit")
    assert requests[0] == requests[1]
    for request in requests:
        model, network = request.model, request.network
        assert tuple(model.nodes.addresses) == ("head", "other", "site", "site/relay", "target")
        assert all(
            got is expected
            for got, expected in zip(network.node_switchover, (True, False, None, None, None), strict=True)
        )
        assert network.node_local_repair == (None,) * 5
        assert request.solver == "netgraph"
        assert request.forwarding_models[0].mesh == "m"
        assert model.links.address(request.studies[0].cases.links.targets_at(1)) == ["direct"]


def test_one_rule_sets_both_flags_and_is_written_as_a_rule(tmp_path: Path) -> None:
    document = _document()
    nodes = document["network"]["nodes"]
    del nodes["head"]["switchover"], nodes["other"]["switchover"]
    document["rules"] = [{"nodes": "**", "set": {"local_repair": True, "switchover": True}}]
    for make_model in _inputs(tmp_path, document):
        model = make_model()
        network = ask(model, "fit").network
        assert len(network.node_switchover) == len(model.nodes) == 5
        assert all(flag is True for flag in network.node_switchover)
        assert network.node_local_repair == (True,) * 5
        written = yaml.safe_load(write_model(model))
        assert written["rules"] == document["rules"]
        assert written["network"]["nodes"] == nodes

    del document["rules"]
    assert ask(build_model(document), "fit").network.node_switchover == (None,) * 5


@pytest.mark.parametrize("value", [1, "true"])
def test_non_flag_refusal_names_the_same_field_from_file_and_code(tmp_path: Path, value: object) -> None:
    document = _document()
    document["network"]["nodes"]["head"]["switchover"] = value
    for make_model in _inputs(tmp_path, document):
        with pytest.raises(Refused) as refused:
            make_model()
        (issue,) = refused.value.refusals
        assert (issue.rule, issue.message, issue.elements) == (
            "type",
            "node 'head' switchover must be a boolean",
            (),
        )
        assert tuple(p.key_path for p in issue.places) == (("network", "nodes", "head", "switchover"),)

    document["network"]["nodes"]["head"]["switchover"] = True
    for make_model in _inputs(tmp_path, document):
        assert ask(make_model(), "fit").network.node_switchover[0] is True
