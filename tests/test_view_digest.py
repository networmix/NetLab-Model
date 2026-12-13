"""Byte vectors and reference boundaries for the detailed view."""

from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
import yaml
from _netgraph import netgraph_replay

from netlab_model import (
    Index,
    Model,
    Place,
    RecordValue,
    Refused,
    ask,
    attach,
    build_model,
    build_results,
    forwarding_records,
    read_model,
    read_results,
    view_digest,
    write_model,
)
from netlab_model._view_encoding import JsonValue, iter_json


def _digest(text: str) -> str:
    return "sha256:" + sha256(text.encode()).hexdigest()


def test_forwarding_encoding_vector() -> None:
    forwarding: Mapping[str, JsonValue] = {
        "z-drop": {"node": "z", "domain": "one", "destination": "t", "action": "drop"},
        "s-out": {"node": "s", "next_hops": ["st", "sz"], "destination": "t", "domain": "one"},
        "t-in": {"node": "t", "domain": "one", "destination": "t", "action": "receive"},
    }
    text = "".join(iter_json(forwarding))
    assert text == (
        '{"s-out":{"destination":"t","domain":"one","next_hops":["st","sz"],"node":"s"},'
        '"t-in":{"action":"receive","destination":"t","domain":"one","node":"t"},'
        '"z-drop":{"action":"drop","destination":"t","domain":"one","node":"z"}}'
    )
    assert _digest(text) == "sha256:c5cd9ffbd96edec76e0174419fa22056a14e0be90e6d8f8722c04b46350ee9a4"


@pytest.mark.parametrize(
    ("name", "inside", "border", "hops", "offered", "delivered"),
    [
        pytest.param(
            "source-weights",
            ["M"],
            ["A", "B", "T"],
            {"A": "am", "B": "bm", "M": "mt"},
            [1000, 1],
            [1000, 1],
            id="source-weights",
        ),
        pytest.param(
            "s-controller",
            ["A1", "A2", "A3", "A4"],
            ["S", "T"],
            {"S": None},
            [300],
            [0],
            id="s-controller",
        ),
    ],
)
def test_controller_selections_round_trip_answers(
    name: str,
    inside: list[str],
    border: list[str],
    hops: dict[str, str | None],
    offered: list[int],
    delivered: list[int],
    tmp_path: Path,
) -> None:
    source = Path(__file__).parent / "data" / f"view-{name}.yaml"
    selected = read_model(source)
    digest = view_digest(selected)
    document: dict[str, Any] = yaml.safe_load(source.read_text())
    policy = document["domains"]["carrying"]["forwarding"]
    policy["igp_domain"] = inside[0] if len(inside) == 1 else inside
    policy["bgp_edge"] = border
    literal = build_model(document)
    assert view_digest(literal) != digest

    for model in (selected, literal):
        (forwarding,) = ask(model, "fit").forwarding_models
        controller = forwarding.wcmp_controller
        assert controller is not None
        assert model.nodes.address(controller.igp_domain) == inside
        assert model.nodes.address(controller.bgp_edge) == border

    # The first network has one next hop per router for T. The second has no path to T.
    rows: list[RecordValue] = [
        {
            "node": node,
            "domain": "carrying",
            "destination": "T",
            **({"next_hops": [{"link": hop}]} if hop else {"action": "drop"}),
        }
        for node, hop in hops.items()
    ]
    rows.append({"node": "T", "domain": "carrying", "destination": "T", "action": "receive"})
    for spelling, model in (("selected", selected), ("literal", literal)):
        written: dict[str, Any] = yaml.safe_load(write_model(model))
        written["questions"]["fit"]["forwarding"] = {"table": "recorded"}
        record: dict[str, RecordValue] = {
            "model": {"digest": view_digest(model), "producer": "fixture"},
            "forwarding": rows,
        }
        seed = {"results": {"recorded": record}}
        replay = build_model(written)
        path = tmp_path / f"{spelling}-answers.yaml"
        request = ask(replay, "fit", results=build_results(seed))
        answer = attach(replay, request, netgraph_replay(request, 1))
        captured = forwarding_records(answer, {(0, 0): "recorded"}, producer="fixture")
        assert captured == seed
        path.write_text(yaml.safe_dump(captured))
        read_back = ask(replay, "fit", results=read_results(path))
        (study,) = attach(replay, read_back, netgraph_replay(read_back, 1)).studies
        assert study.value("offered", 0) == offered
        assert study.value("admitted", 0) == delivered
        assert study.value("delivered", 0) == delivered
        assert study.value("unadmitted", 0) == [
            offer - sent for offer, sent in zip(offered, delivered, strict=True)
        ]
        assert study.value("excused", 0) == [0] * len(offered)


def test_view_keeps_stated_forwarding_and_mesh_selections() -> None:
    model = build_model(
        yaml.safe_load(
            """network:
  nodes: {a: {attrs: {role: core}}, t: {}}
domains:
  net:
    nodes: '**'
    forwarding:
      routing: wcmp_controller
      igp_domain: {nodes: '*', match: {attrs.role: core}}
      bgp_edge: {nodes: [t]}
    meshes:
      m: {routing: centralized_te, count: 1, demands: [d, {match: {priority: 1}}]}
demands:
  d: {source: a, destination: t, rate: 1}
  e: {source: a, destination: t, rate: 1, priority: 1}
"""
        )
    )
    assert view_digest(model) == _digest(
        '{"domains":[["net",{"forwarding":{"bgp_edge":{"nodes":["t"]},'
        '"igp_domain":{"match":{"attrs.role":"core"},"nodes":"*"},"routing":"wcmp_controller"},'
        '"meshes":{"m":{"count":1,"demands":["d",{"match":{"priority":1}}],"routing":"centralized_te"}},'
        '"nodes":["a","t"]}]],"links":[],"nodes":[["a",{"attrs":{"role":"core"}}],["t",{}]]}'
    )


@pytest.mark.parametrize("end", ["b[01]", "b", "b[1..2]"])
def test_by_end_address_family_and_range(end: str, tmp_path: Path) -> None:
    text = f"""components: {{O: {{}}}}
network:
  nodes:
    S:
      nodes: {{a: {{}}, b: {{count: 2}}}}
      links:
        l:
          ends: [a, '{end}']
          capacity: 10
          hardware: {{'{end}': {{component: O}}}}
"""
    path = tmp_path / "model.yaml"
    path.write_text(text, encoding="utf-8")
    hardware = '{"component":"O"}'
    if end == "b[01]":
        links = f'{{"capacity":10,"hardware":{{"S/b[1]":{hardware}}},"wires":[["S/a","S/b[1]"]]}}'
    else:
        wires = ",".join(f'["S/a","S/b[{i}]",{{"hardware":{{"S/b[{i}]":{hardware}}}}}]' for i in (1, 2))
        links = f'{{"capacity":10,"wires":[{wires}]}}'
    expected = f'{{"domains":[],"links":[["S/l",{links}]],"nodes":[["S",{{}}],["S/a",{{}}],'
    expected += '["S/b[1]",{}],["S/b[2]",{}]]}'
    for model in (read_model(path), build_model(yaml.safe_load(text))):
        assert view_digest(model) == _digest(expected)


def test_component_list_must_name_one_component() -> None:
    def read(names: list[str]) -> Model:
        return build_model(
            {
                "components": {"O": {}, "P": {}},
                "network": {"nodes": {"a": {"hardware": {"component": names}}}},
            }
        )

    assert view_digest(read(["O"])) == _digest(
        '{"domains":[],"links":[],"nodes":[["a",{"hardware":{"component":"O"}}]]}'
    )
    with pytest.raises(Refused) as error:
        read(["O", "P"])
    (issue,) = error.value.refusals
    assert issue.rule == "names-two"
    assert [place.key_path for place in issue.places] == [("network", "nodes", "a", "hardware", "component")]


def test_hardware_on_link_holder_is_refused_at_read() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "components": {"O": {}},
                "network": {
                    "nodes": {"a": {"count": 2}, "b": {"count": 2}},
                    "links": {
                        "h": {
                            "expand": {"vars": [{"i": [1, 2]}]},
                            "ends": ["a[$i]", "b[$i]"],
                            "hardware": {"a[$i]": {"component": "O"}},
                            "links": {"p": {"ends": ["a[$i]", "b[$i]"], "capacity": 10}},
                        }
                    },
                },
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "rule-refused"
    assert [place.key_path for place in issue.places] == [("network", "links", "h", "hardware")]


def test_bound_end_and_carrier_keys_use_the_supplied_coordinate() -> None:
    model = build_model(
        {
            "components": {"O": {}},
            "network": {
                "nodes": {"a": {"location": "p"}, "b": {"count": 2, "location": "q"}},
                "links": {
                    "l": {
                        "expand": {"vars": [{"k": [1, 2]}]},
                        "ends": ["a", "b[$k]"],
                        "hardware": {"b[$k]": {"component": "O"}},
                        "capacity": 10,
                        "via": {"rail[$k]": 1},
                    }
                },
            },
            "physical": {"p": {}, "q": {}, "rail": {"count": 2, "ends": ["p", "q"]}},
        }
    )
    assert view_digest(model) == _digest(
        '{"domains":[],"links":[["l[1]",{"capacity":10,'
        '"hardware":{"b[1]":{"component":"O"}},"via":{"rail[1]":1},"wires":[["a","b[1]"]]}],'
        '["l[2]",{"capacity":10,'
        '"hardware":{"b[2]":{"component":"O"}},"via":{"rail[2]":1},"wires":[["a","b[2]"]]}]],'
        '"nodes":[["a",{"location":"p"}],["b[1]",{"location":"q"}],["b[2]",{"location":"q"}]]}'
    )


@pytest.mark.parametrize("leaf_family", [False, True])
@pytest.mark.parametrize("holding", [False, True])
def test_bound_by_end_keys_keep_unindexed_family_steps(leaf_family: bool, holding: bool) -> None:
    devices: dict[str, object] = {"dev": {"count": 2}}
    template = "pod/dev[$i]"
    if leaf_family:
        devices = {"room": {"count": 2, "nodes": devices}}
        template = "pod/room[$i]/dev"
    nodes = {"pod": {"count": 2, "nodes": devices}, "sink": {}}

    def end_record(end: str) -> dict[str, object]:
        record: dict[str, object] = {
            "ends": [end, "sink"],
            "capacity": 10,
            "hardware": {end: {"component": "O"}},
        }
        if holding:
            record["links"] = {
                "inner": {"capacity": record.pop("capacity"), "hardware": record.pop("hardware")}
            }
        return record

    bound = build_model(
        {
            "components": {"O": {}},
            "network": {
                "nodes": nodes,
                "links": {"up": {"expand": {"vars": [{"i": [1, 2]}]}, **end_record(template)}},
            },
        }
    )
    literal = build_model(
        {
            "components": {"O": {}},
            "network": {
                "nodes": nodes,
                "links": {
                    "up": {"count": 2},
                    **{f"up[{i}]": end_record(template.replace("$i", str(i))) for i in (1, 2)},
                },
            },
        }
    )
    assert list(bound.links.addresses) == list(literal.links.addresses)
    for end in ("end_a", "end_b"):
        assert bound.links.column(end).decode(range(len(bound.links))) == literal.links.column(end).decode(
            range(len(literal.links))
        )
    assert view_digest(bound) == view_digest(literal)


@pytest.mark.parametrize("supply", ["record", "rule", "mixed", "record-with-rule", "mixed-batched"])
@pytest.mark.parametrize("from_file", [False, True])
def test_component_refusal_points_to_its_statement(supply: str, from_file: bool, tmp_path: Path) -> None:
    from_record = supply in {"record", "record-with-rule"}
    leaf = "default_optic" if supply == "rule" else "component"
    optic = f"{leaf}: [O]"
    node = f"      hardware: {{{optic}}}\n" if from_record else "      hardware: {count: 1}\n"
    if supply == "rule":
        node = "      attrs: {}\n"
    if supply == "mixed-batched":
        node += "    z: {}\n"
    rule_setting = "count: 1" if from_record else optic
    rules = (
        f"rules:\n  - nodes: n\n    set:\n      hardware: {{{rule_setting}}}\n" if supply != "record" else ""
    )
    if supply == "mixed-batched":
        rules += "  - nodes: z\n    set: {hardware: {component: [P]}}\n"
    text = "network:\n  nodes:\n    n:\n" + node + rules
    if supply == "mixed-batched":
        text += "components: {P: {}}\n"
    path = tmp_path / "model.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(Refused) as error:
        if from_file:
            read_model(path)
        else:
            build_model(yaml.safe_load(text))
    (issue,) = error.value.refusals
    assert issue.rule == "name-does-not-resolve"
    (place,) = issue.places
    if from_record:
        assert place.key_path == ("network", "nodes", "n", "hardware", leaf)
    else:
        assert place.key_path == ("rules", Index(0), "set", "hardware", leaf)
    if from_file:
        line = next(i for i, source in enumerate(text.splitlines(), 1) if "[O]" in source)
        column = text.splitlines()[line - 1].index("[O]") + 1
        assert place == Place(str(path), line, column, place.key_path)
    else:
        assert place == Place("<records#1>", key_path=place.key_path)
