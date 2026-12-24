from __future__ import annotations

import subprocess
import sys
from enum import Enum, IntEnum, StrEnum, auto
from pathlib import Path
from typing import Literal

import numpy as np
import pytest
from _composition_inputs import compose_files, compose_records

from netlab_model import (
    Absent,
    Index,
    Model,
    NumberPath,
    NumericColumn,
    Place,
    RecordValue,
    Refused,
    Table,
    ask,
    build_model,
    read_model,
    select,
    write_model,
)

EXAMPLE = Path(__file__).parent / "data" / "three_node.yaml"


def load_text(tmp_path: Path, text: str, name: str = "model.yaml") -> Model:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return read_model(path)


def _places(error: Refused) -> tuple[Place, ...]:
    return tuple(
        Place(place.source, place.line, place.column) if place.line else place
        for refusal in error.refusals
        for place in refusal.places
    )


def _wires(model: Model) -> list[tuple[object, tuple[object, object]]]:
    return [(row.address, (row["end_a"], row["end_b"])) for row in model.links]


def _cell(model: Model, table: Table, row: int, field: str) -> tuple[object, Place]:
    column = table.column(field)
    place = model.place(int(column.place[row]))
    return column.decode([row])[0], Place(place.source, place.line, place.column) if place.line else place


def _names(model: Model, question: str = "fit") -> list[str]:
    row = int(model.questions.rows([question])[0])
    return model.demands.address(model.questions.relation("demands").targets_at(row))


def _demand_rows(model: Model) -> list[tuple[object, ...]]:
    return [
        (
            row.address,
            model.nodes.address(model.demands.relation("source").targets_at(row.row)),
            model.nodes.address(model.demands.relation("destination").targets_at(row.row)),
            row["rate"],
        )
        for row in model.demands
        if not row["is_set"]
    ]


def _resolved(model: Model) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    metric = model.links.effective("metric").value
    return (
        [(node.address, node["is_leaf"], node["attrs"]) for node in model.nodes],
        [
            (wire, row["capacity"], row["metric"], metric.decode([row.row])[0], row["attrs"])
            for wire, row in zip(_wires(model), model.links, strict=True)
        ],
    )


def test_three_node_model(tmp_path: Path) -> None:
    model = read_model(EXAMPLE)
    a = tmp_path / "network.yaml"
    b = tmp_path / "workload.yaml"
    network, workload = EXAMPLE.read_text(encoding="utf-8").split("demands:\n")
    a.write_text(network, encoding="utf-8")
    b.write_text("demands:\n" + workload, encoding="utf-8")
    produced = build_model(
        {
            "network": {
                "nodes": {"A": {}, "B": {}, "C": {}},
                "links": {
                    "ab-small": {"ends": ("A", "B"), "capacity": 4},
                    "ab-large": {"ends": ("B", "A"), "capacity": 6},
                    "bc": {"ends": ("B", "C"), "capacity": 8},
                },
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"ac": {"source": "A", "destination": "C", "rate": 9}},
            "questions": {"fit": {"type": "placement", "demands": "ac"}},
        }
    )
    assert compose_files([a, b]) == compose_files([b, a]) == produced == model
    reread = load_text(tmp_path, write_model(produced))
    assert reread == produced
    assert _resolved(model) == _resolved(produced) == _resolved(reread) == _resolved(compose_files([a, b]))
    assert [(node.address, node["is_leaf"]) for node in model.nodes] == [
        ("A", True),
        ("B", True),
        ("C", True),
    ]
    caps = model.links.column("capacity")
    assert caps.decode([0, 1, 2]) == [6, 4, 8]
    actual = [model.place(int(value)) for value in caps.place]
    assert actual == [
        Place(str(EXAMPLE), 5, 40, ("network", "links", "ab-large", "capacity")),
        Place(str(EXAMPLE), 4, 40, ("network", "links", "ab-small", "capacity")),
        Place(str(EXAMPLE), 6, 34, ("network", "links", "bc", "capacity")),
    ]
    assert _demand_rows(model) == [("ac", ["A"], ["C"], 9)]
    ac = model.demands[0]
    assert (ac["priority"], ac["holder"], ac["attrs"]) == (Absent(),) * 3
    assert _names(model) == ["ac"]
    assert model.questions[0]["forwarding"] == Absent()


def test_conflicting_statements(tmp_path: Path) -> None:
    other = tmp_path / "other.yaml"
    other.write_text("network:\n  links:\n    ab-small:\n      capacity: 4\n", encoding="utf-8")
    assert compose_files([EXAMPLE, other]) == read_model(EXAMPLE)
    other.write_text("network:\n  links:\n    ab-small:\n      capacity: 5\n", encoding="utf-8")
    with pytest.raises(Refused, match=r"network.links.ab-small.capacity: 4 and 5") as error:
        compose_files([EXAMPLE, other])
    assert _places(error.value) == (Place(str(EXAMPLE), 4, 40), Place(str(other), 4, 17))
    other.write_text("demands:\n  ac:\n    rate: 10\n", encoding="utf-8")
    with pytest.raises(Refused, match=r"demands.ac.rate: 9 and 10") as error:
        compose_files([EXAMPLE, other])
    assert _places(error.value) == (Place(str(EXAMPLE), 9, 41), Place(str(other), 3, 11))
    assert read_model(EXAMPLE).demands[0]["rate"] == 9


def test_alternative_files(tmp_path: Path) -> None:
    nodes = tmp_path / "nodes.yaml"
    nodes.write_text("network: {nodes: {A: {}, B: {}}}\n", encoding="utf-8")
    a = tmp_path / "one.yaml"
    a.write_text("network: {links: {one: {ends: [A, B], capacity: 4}}}\n", encoding="utf-8")
    b = tmp_path / "two.yaml"
    b.write_text("network: {links: {two: {ends: [B, A], capacity: 4}}}\n", encoding="utf-8")
    assert _wires(compose_files([nodes, a])) == [("one", ("A", "B"))]
    assert _wires(compose_files([nodes, b])) == [("two", ("A", "B"))]
    assert set(_wires(compose_files([nodes, a, b]))) == {
        ("one", ("A", "B")),
        ("two", ("A", "B")),
    }


def test_compose_demand_set(tmp_path: Path) -> None:
    a = tmp_path / "priority.yaml"
    b = tmp_path / "demands.yaml"
    a.write_text("demands: {gold: {priority: 0}}\n", encoding="utf-8")
    b.write_text(
        "network: {nodes: {X: {}, Y: {}}}\n"
        "domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}\n"
        "demands: {gold: {demands: {d1: {source: X, destination: Y, rate: 10}, "
        "d2: {source: Y, destination: X, rate: 5}}}}\n"
        "questions: {fit: {type: placement, demands: gold}}\n",
        encoding="utf-8",
    )
    model = compose_files([a, b])
    assert model == compose_files([b, a])
    assert _names(model) == ["gold/d1", "gold/d2"]
    assert _demand_rows(model) == [("gold/d1", ["X"], ["Y"], 10), ("gold/d2", ["Y"], ["X"], 5)]
    assert [model.demands[i]["holder"] for i in (1, 2)] == ["gold", "gold"]
    assert model.demands.column("priority").decode([1, 2]) == [Absent(), Absent()]
    effective = model.demands.effective("priority")
    assert effective.value.decode([1, 2]) == [0, 0]
    assert effective.source.tolist() == [0, 0, 0]
    assert [model.place(int(effective.places.targets_at(i)[0])) for i in (1, 2)] == [
        Place(str(a), 1, 28, ("demands", "gold", "priority")),
    ] * 2
    with pytest.raises(Refused, match="demand 'gold' must state source"):
        read_model(a)


def test_holding_and_addresses(tmp_path: Path) -> None:
    model = load_text(
        tmp_path,
        "network:\n"
        "  nodes:\n"
        "    PoP: {nodes: {}}\n"
        "    site:\n"
        "      nodes: {edge: {attrs.role: border}, spare: {}}\n"
        "      links: {local: {ends: [edge, /site/spare], capacity: 3}}\n"
        "  links: {up: {ends: [site/edge, PoP], capacity: 10}}\n",
    )
    assert [(row.address, row["is_leaf"]) for row in model.nodes] == [
        ("PoP", True),
        ("site", False),
        ("site/edge", True),
        ("site/spare", True),
    ]
    assert model.nodes[2]["attrs"] == {"role": "border"}
    tag = model.nodes.column("attrs.role")
    assert tag.decode([2]) == ["border"]
    assert model.place(int(tag.place[2])) == Place(
        str(tmp_path / "model.yaml"), 5, 34, ("network", "nodes", "site", "nodes", "edge", "attrs", "role")
    )
    assert set(_wires(model)) == {
        ("up", ("PoP", "site/edge")),
        ("site/local", ("site/edge", "site/spare")),
    }
    round_trip = load_text(tmp_path, write_model(model), "written.yaml")
    assert round_trip == model
    assert round_trip.nodes[2]["attrs"] == {"role": "border"}

    with pytest.raises(Refused, match="'site' is a holder with leaves site/edge"):
        load_text(
            tmp_path,
            "network: {nodes: {site: {nodes: {edge: {}}}, X: {}},"
            " links: {a: {ends: [site, X], capacity: 10}}}",
        )
    with pytest.raises(Refused, match="'X' lies outside 'site'"):
        load_text(
            tmp_path,
            "network: {nodes: {X: {}, site: {nodes: {edge: {}},"
            " links: {a: {ends: [edge, /X], capacity: 10}}}}}",
        )
    with pytest.raises(Refused, match="'site/X' names no record"):
        load_text(
            tmp_path,
            "network: {nodes: {X: {}, site: {nodes: {edge: {}},"
            " links: {a: {ends: [edge, X], capacity: 10}}}}}",
        )
    with pytest.raises(Refused, match="'site/edge' names no record"):
        load_text(
            tmp_path,
            "network: {nodes: {site: {nodes: {}}, X: {}}, links: {a: {ends: [site/edge, X], capacity: 10}}}",
        )
    with pytest.raises(Refused, match="null states nothing") as error:
        load_text(tmp_path, "network:\n  nodes:\n    site:\n      nodes:\n        edge:\n")
    assert _places(error.value) == (Place(str(tmp_path / "model.yaml"), 5, 14),)


def test_counted_members(tmp_path: Path) -> None:
    model = load_text(
        tmp_path,
        "network:\n"
        "  nodes: {A: {count: 1}, B: {count: 2}}\n"
        "  links: {ab: {count: 2, ends: ['A[1]', 'B[2]'], capacity: 1}}\n"
        "domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}\n"
        "demands: {d: {count: 2, source: 'A[1]', "
        "destination: 'B[2]', rate: 3}}\n"
        "questions: {fit: {type: placement, demands: d}}\n",
    )
    assert [node.address for node in model.nodes] == ["A[1]", "B[1]", "B[2]"]
    assert _wires(model) == [
        ("ab[1]", ("A[1]", "B[2]")),
        ("ab[2]", ("A[1]", "B[2]")),
    ]
    assert _demand_rows(model) == [
        ("d[1]", ["A[1]"], ["B[2]"], 3),
        ("d[2]", ["A[1]"], ["B[2]"], 3),
    ]
    assert _names(model) == ["d[1]", "d[2]"]
    with pytest.raises(Refused, match=r"'B\[3\]' names no record"):
        load_text(tmp_path, write_model(model).replace("B[2]", "B[3]"))
    zero = load_text(tmp_path, "network: {nodes: {A: {count: 0}}, links: {w: {count: 0, ends: [A, A]}}}")
    assert len(zero.nodes) == len(zero.links) == 0
    assert zero.nodes.rows(["A"]).tolist() == []
    assert select(zero, {"nodes": "A"}).rows.tolist() == []
    assert load_text(tmp_path, write_model(model)) == model


@pytest.mark.parametrize(
    ("form", "rule"),
    [("'A[$k]'", "unbound-variable"), ("'A[group 1 of size 0]'", "invalid-index")],
)
def test_later_address_forms(tmp_path: Path, form: str, rule: str) -> None:
    model = "network:\n  nodes: {A: {count: 2}, B: {}}\n  links:\n    a: {ends: [%s, B], capacity: 10}\n"
    assert len(load_text(tmp_path, model % "'A[1..2]'").links) == 2
    with pytest.raises(Refused) as error:
        load_text(tmp_path, model % form)
    assert error.value.refusals[0].rule == rule
    assert _places(error.value) == (Place(str(tmp_path / "model.yaml"), 4, 16),)


def test_blueprint_count_gap(tmp_path: Path) -> None:
    declarations = (
        "blueprints: {hall: {nodes: {rack: {count: required}, spine: {}},"
        " links: {up: {ends: [rack, spine], capacity: 4}}}}\n"
        "network: {nodes: {west: {blueprint: hall, nodes: {rack: {count: 2}}},"
        " east: {blueprint: hall, nodes: {rack: {count: 1}}}}}\n"
    )
    model = load_text(tmp_path, declarations)
    assert [row.address for row in model.nodes if row["is_leaf"]] == [
        "east/rack[1]",
        "east/spine",
        "west/rack[1]",
        "west/rack[2]",
        "west/spine",
    ]
    assert set(_wires(model)) == {
        ("west/up", ("west/rack[1]", "west/spine")),
        ("west/up", ("west/rack[2]", "west/spine")),
        ("east/up", ("east/rack[1]", "east/spine")),
    }
    assert len(load_text(tmp_path, declarations.splitlines()[0]).links) == 0
    with pytest.raises(Refused, match="blueprint instance 'east' leaves required count on 'rack' unfilled"):
        load_text(tmp_path, declarations.replace(", nodes: {rack: {count: 1}}", ""))
    assert load_text(tmp_path, write_model(model)) == model


def test_unordered_pairs_and_link_cells(tmp_path: Path) -> None:
    model = load_text(
        tmp_path,
        "network:\n"
        "  nodes: {sw: {count: 3}, two: {count: 2}, z: {}}\n"
        "  links:\n"
        "    mesh: {count: 2, ends: [sw, sw], capacity: 10}\n"
        "    fans: {ends: [two, z], capacity: 0, metric: 5, attrs.layer: access}\n"
        "    plain: {ends: [z, two], capacity: 10}\n",
    )
    rows = dict(zip(_wires(model), model.links, strict=True))
    assert set(rows) == {
        ("mesh[1]", ("sw[1]", "sw[2]")),
        ("mesh[1]", ("sw[1]", "sw[3]")),
        ("mesh[1]", ("sw[2]", "sw[3]")),
        ("mesh[2]", ("sw[1]", "sw[2]")),
        ("mesh[2]", ("sw[1]", "sw[3]")),
        ("mesh[2]", ("sw[2]", "sw[3]")),
        ("fans", ("two[1]", "z")),
        ("fans", ("two[2]", "z")),
        ("plain", ("two[1]", "z")),
        ("plain", ("two[2]", "z")),
    }
    source = str(tmp_path / "model.yaml")
    assert len(model.links) == 10
    for ends in (("two[1]", "z"), ("two[2]", "z")):
        fans = rows[("fans", ends)]
        assert _cell(model, model.links, fans.row, "metric") == (5, Place(source, 5, 49))
        assert _cell(model, model.links, fans.row, "capacity") == (0, Place(source, 5, 38))
        effective = model.links.effective("metric").value
        assert effective.decode([fans.row]) == [5]
        assert fans["attrs"] == {"layer": "access"}
        plain = rows[("plain", ends)]
        assert (plain["capacity"], plain["metric"], effective.decode([plain.row])[0], plain["attrs"]) == (
            10,
            Absent(),
            1,
            Absent(),
        )
    assert model.links[0].address == model.links[0].address
    assert model.links[0] is not model.links[0]
    with pytest.raises(IndexError):
        _ = model.links[-len(model.links) - 1]
    assert load_text(tmp_path, write_model(model)) == model
    with pytest.raises(Refused, match="ends do not join two different nodes"):
        load_text(tmp_path, "network: {nodes: {one: {}}, links: {mesh: {ends: [one, one], capacity: 10}}}")
    with pytest.raises(Refused) as error:
        load_text(
            tmp_path,
            "network: {nodes: {A: {nodes: {a: {}, b: {}}}}, "
            "links: {h: {ends: [A, A], links: {w: {ends: [A/a, A/b], capacity: 10}}}}}",
        )
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "link-has-no-pair",
        "link 'h': ends do not join two different nodes",
        ("h",),
    )
    with pytest.raises(Refused, match="undeclared field 'among'"):
        load_text(tmp_path, "network: {nodes: {one: {}}, links: {mesh: {among: one}}}")


def test_named_value_keeps_wire_statement_place(tmp_path: Path) -> None:
    model = load_text(
        tmp_path,
        "vars: {amount: 3}\n"
        "network:\n"
        "  nodes: {A: {}, B: {}}\n"
        "  links: {ab: {ends: [A, B], capacity: $amount}}\n",
    )
    assert _cell(model, model.links, 0, "capacity") == (3, Place(str(tmp_path / "model.yaml"), 4, 40))
    assert load_text(tmp_path, write_model(model), "written.yaml") == model


def test_producer_snapshot() -> None:
    tags: dict[str, RecordValue] = {"kind": "leaf"}
    ends: list[RecordValue] = ["A", "B"]
    link: dict[str, RecordValue] = {"ends": ends, "capacity": 2**64 + 1}
    model = build_model({"network": {"nodes": {"A": {"attrs": tags}, "B": {}}, "links": {"ab": link}}})
    written = write_model(model)
    tags["kind"] = "changed"
    ends[0] = "elsewhere"
    link["capacity"] = 0
    assert write_model(model) == written
    assert _wires(model)[0] == ("ab", ("A", "B"))
    assert _cell(model, model.links, 0, "capacity") == (
        2**64 + 1,
        Place("<records#1>", key_path=("network", "links", "ab", "capacity")),
    )
    assert model.nodes[0]["attrs"] == {"kind": "leaf"}


@pytest.mark.parametrize("name", ["physical", "match", "a.b", "a/b", "a b", "a~b", "a,b", "a*b"])
def test_reserved_names(name: str) -> None:
    assert build_model({"network": {"nodes": {"physical-cuts": {}}}}).nodes[0].address == "physical-cuts"
    with pytest.raises(Refused, match="invalid node name") as error:
        build_model({"network": {"nodes": {name: {}}}})
    assert _places(error.value) == (Place("<records#1>", key_path=("network", "nodes", name)),)


@pytest.mark.parametrize("field", ["source", "destination", "rate"])
def test_required_demand_fields(tmp_path: Path, field: str) -> None:
    body = {"source": "A", "destination": "B", "rate": "7"}
    body.pop(field)
    with pytest.raises(Refused, match=f"demand 'd' must state {field}") as error:
        declaration = ", ".join(f"{key}: {value}" for key, value in body.items())
        load_text(tmp_path, f"network: {{nodes: {{A: {{}}, B: {{}}}}}}\ndemands: {{d: {{{declaration}}}}}")
    assert _places(error.value) == (Place(str(tmp_path / "model.yaml"), 2, 14),)


def test_document_and_question_boundaries(tmp_path: Path) -> None:
    source = """network: {nodes: {A: {}, B: {}}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: A, destination: B, rate: 2}}
questions: {fit: {type: max_flow, source: A, destination: B}}
units: {rate: Gb/s, resolution: auto}
"""
    model = load_text(tmp_path, source)
    assert getattr(model.units.rate, "value") == "Gb/s"
    assert getattr(model.units.resolution, "value") == "auto"
    assert model.domains.column("forwarding").decode([0]) == [{"routing": "shortest_paths"}]
    assert load_text(tmp_path, write_model(model)) == model
    with pytest.raises(Refused, match="node declarations must be a map"):
        load_text(tmp_path, "network: {nodes: [A, B]}")
    with pytest.raises(Refused, match="undeclared section 'variant'"):
        load_text(tmp_path, source + "variant: {wiring: parity}\n")
    with pytest.raises(Refused, match="undeclared section 'modules'"):
        load_text(tmp_path, source + "modules: [network]\n")
    assert ask(model, "fit").flows is not None
    with pytest.raises(Refused, match="question 'fit': undeclared field 'outputs'"):
        load_text(tmp_path, source.replace("destination: B}", "destination: B, outputs: {}}"))
    keyed = load_text(tmp_path, "network: {nodes: {x: {count: 2}, 'x[1]': {attrs: {x: 1}}}}")
    assert keyed.nodes.column("attrs.x").decode([0, 1]) == [1, Absent()]
    assert "rules: []" in write_model(load_text(tmp_path, source + "rules: []\n"))


def test_empty_and_failed_read(tmp_path: Path) -> None:
    empty = build_model({})
    assert compose_files([]) == empty == load_text(tmp_path, "{}\n")
    assert len(empty.nodes) == len(empty.links) == 0
    assert write_model(empty) == "{}\n"
    with pytest.raises(Refused, match="cannot read document") as error:
        read_model(tmp_path / "missing.yaml")
    assert _places(error.value) == (Place(str(tmp_path / "missing.yaml"), 1, 1),)
    with pytest.raises(Refused, match="did not find expected node content"):
        load_text(tmp_path, "network: {\n")
    with pytest.raises(Refused, match="duplicate YAML key"):
        load_text(tmp_path, "network: {nodes: {A: {}, A: {count: 2}}}")
    assert load_text(tmp_path, "network: {nodes: {A: {}}}").nodes[-1].address == "A"


def test_package_imports_without_engine() -> None:
    script = """
import importlib
import pkgutil
import sys

class NoEngine:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {"ngraph", "netgraph_core"}:
            raise AssertionError(f"netlab_model tried to import {fullname}")
        return None

sys.meta_path.insert(0, NoEngine())
from pathlib import Path

import netlab_model
from netlab_model import ask, read_model

for module in pkgutil.walk_packages(netlab_model.__path__, netlab_model.__name__ + "."):
    importlib.import_module(module.name)

model = read_model(Path(sys.argv[1]))
assert model.nodes[0].address == "A"
assert ask(model, "fit").network.capacity.from_a.decode([1]) == [4]
assert ask(model, "fit").network.capacity.from_b.decode([1]) == [4]
"""
    subprocess.run([sys.executable, "-c", script, str(EXAMPLE)], check=True, timeout=5)


def test_wide_written_capacity(tmp_path: Path) -> None:
    # 2**53 + 1 is the first positive integer that binary64 cannot distinguish
    # from its predecessor. Both fields must retain the exact integer.
    model = load_text(
        tmp_path,
        "network: {nodes: {A: {}, B: {}}, links:"
        " {ab: {ends: [A, B], capacity: 9007199254740993, metric: 9007199254740993}}}",
    )
    for candidate in (model, load_text(tmp_path, write_model(model), "expanded.yaml")):
        assert candidate.links[0]["capacity"] == 9007199254740993
        assert candidate.links[0]["metric"] == 9007199254740993
        assert candidate.links.effective("metric").value.decode([0]) == [9007199254740993]


def test_demand_with_several_leaves_requires_a_mode_at_read(tmp_path: Path) -> None:
    text = (
        "network: {nodes: {A: {count: 2}, B: {}}}\ndemands: {d: {source: %s, destination: B, rate: 5%s}}\n"
        "questions: {q: {type: placement, demands: d}}"
    )
    assert _demand_rows(load_text(tmp_path, text % ("'A[1]'", "")))[0][1] == ["A[1]"]
    with pytest.raises(Refused) as error:
        load_text(tmp_path, text % ("A", ""))
    (refusal,) = error.value.refusals
    assert refusal.rule == "presence"
    assert refusal.places[0].key_path == ("demands", "d")
    assert "mode" in refusal.message
    model = load_text(tmp_path, text % ("A", ", mode: pairwise"))
    assert _demand_rows(model)[0][1] == ["A[1]", "A[2]"]
    with_domain = load_text(
        tmp_path,
        (text % ("A", ", mode: pairwise"))
        + "\ndomains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}",
    )
    assert ask(with_domain, "q").demands.mode == ("pairwise",)


class _LongName(str, Enum):  # noqa: UP042
    RACK = "rack"


class _ShortName(StrEnum):
    RACK = "rack"


class _Count(IntEnum):
    TWO = 2


@pytest.mark.parametrize(
    ("key", "count", "tag", "capacity"),
    [
        ("rack", np.int64(2), True, 4),
        ("rack", 2, np.bool_(True), 4),
        ("rack", 2, True, np.float64(4.5)),
        ("rack", _Count.TWO, True, 4),
        (_ShortName.RACK, 2, _ShortName.RACK, 4),
        (_LongName.RACK, 2, _LongName.RACK, 4),
        (np.str_("rack"), 2, True, 4),
    ],
)
def test_producer_scalars(tmp_path: Path, key: str, count: object, tag: object, capacity: object) -> None:
    model = build_model(
        {
            "network": {
                "nodes": {key: {"count": count, "attrs": {"tag": tag}}, "z": {}},
                "links": {"w": {"ends": [key, "z"], "capacity": capacity}},
            }
        }
    )
    plain = build_model(
        {
            "network": {
                "nodes": {
                    "rack": {"count": 2, "attrs": {"tag": "rack" if isinstance(key, Enum) else True}},
                    "z": {},
                },
                "links": {
                    "w": {"ends": ["rack", "z"], "capacity": 4.5 if isinstance(capacity, np.floating) else 4}
                },
            }
        }
    )
    assert _resolved(model) == _resolved(plain)
    assert load_text(tmp_path, write_model(model)) == plain


@pytest.mark.parametrize(
    ("section", "field", "content"),
    [
        ("network", "count", "  nodes: {sw: {count: %s}}\n"),
        ("demands", "priority", "  d: {source: A, destination: B, rate: 1, priority: %s}\n"),
    ],
)
def test_integer_fields_checked_before_agreement(
    tmp_path: Path, section: str, field: str, content: str
) -> None:
    first, second = tmp_path / "first.yaml", tmp_path / "second.yaml"
    header = "" if section == "network" else "network: {nodes: {A: {}, B: {}}}\n"
    prefix = f"{header}{section}:\n"
    first.write_text(prefix + content % "2", encoding="utf-8")
    invalid = "2.5"
    second.write_text(prefix + content % invalid, encoding="utf-8")
    assert read_model(first) == compose_files([first, first])
    message = f"{field} that is not whole"
    for paths in ([first, second], [second, first]):
        with pytest.raises(Refused, match=message) as error:
            compose_files(paths)
        assert _places(error.value) == (
            Place(str(second), prefix.count("\n") + 1, (content % invalid).index(invalid) + 1),
        )


def test_dotted_ends_use_the_same_agreement(tmp_path: Path) -> None:
    prefix = "network:\n  nodes: {A: {}, B: {}, C: {}}\n  links: {w: {ends: [A, B], capacity: 10}}\n"
    model = load_text(tmp_path, prefix + "  links.w.ends: [/B, /A]\n")
    assert _wires(model) == [("w", ("A", "B"))]
    assert load_text(tmp_path, write_model(model), "written.yaml") == model
    with pytest.raises(Refused, match="conflicting statements for link 'w' ends") as error:
        load_text(tmp_path, prefix + "  links.w.ends: [/C, /A]\n")
    (refusal,) = error.value.refusals
    assert refusal.rule == "stated-twice" and refusal.elements == ("w",)
    assert tuple(place.key_path for place in refusal.places) == (("network", "links", "w", "ends"),) * 2


def test_finite_repeated_blueprint_and_definition_cycle(tmp_path: Path) -> None:
    prefix = "blueprints: {floor: {nodes: {edge: {}}}}\n"
    model = load_text(
        tmp_path,
        prefix + "network: {nodes: {main: {blueprint: floor, nodes: {annex: {blueprint: floor}}}}}",
    )
    assert {node.address for node in model.nodes if node["is_leaf"]} == {"main/edge", "main/annex/edge"}
    with pytest.raises(Refused, match="blueprint cycle floor -> floor"):
        load_text(
            tmp_path,
            "blueprints: {floor: {nodes: {annex: {blueprint: floor}}}}\n"
            "network: {nodes: {main: {blueprint: floor}}}\n",
        )


@pytest.mark.parametrize("end", ["n[group 1 of size 0]", "n[position 1 in cycles of 0]"])
def test_unused_blueprint_checks_address_forms(tmp_path: Path, end: str) -> None:
    good = "blueprints:\n  spare: {links: {w: {ends: [A, B]}}}\n"
    assert not list(load_text(tmp_path, good).links)
    with pytest.raises(Refused) as error:
        load_text(tmp_path, good.replace("[A,", f"['{end}',"))
    assert _places(error.value)[0].line == 2


def test_instance_record_fills_required_blueprint_tag(tmp_path: Path) -> None:
    blueprint = "blueprints: {floor: {nodes: {edge: {attrs: {count: required}}}}}\n"
    body = "network: {nodes: {main: {blueprint: floor, nodes: {edge: {attrs: {count: %s}}}}}}"
    for value in ("required", "replacement"):
        nodes = load_text(tmp_path, blueprint + body % value).nodes
        assert {node.address for node in nodes} == {"main", "main/edge"}
        assert nodes.column("attrs.count").decode(nodes.rows(["main/edge"])) == [value]


def test_vars_and_units_are_ordinary_record_names(tmp_path: Path) -> None:
    model = load_text(
        tmp_path, "network: {nodes: {units: {}, vars: {}}, links: {w: {ends: [vars, units], capacity: 10}}}"
    )
    assert _wires(model) == [("w", ("units", "vars"))]


@pytest.mark.parametrize(
    ("text", "message", "line", "column"),
    [
        ("network:\n  nodes: {}\x00\n", "control characters are not allowed", 2, 12),
        ("network:\n  nodes: {A: {<<: {attrs: {room: west}}}}\n", "YAML merge key '<<' is refused", 2, 19),
    ],
)
def test_yaml_failures_name_the_path_and_place(
    tmp_path: Path, text: str, message: str, line: int, column: int
) -> None:
    assert load_text(tmp_path, "network: {nodes: {A: {}}}").nodes[0].address == "A"
    with pytest.raises(Refused) as error:
        load_text(tmp_path, text)
    path = tmp_path / "model.yaml"
    assert message in str(error.value)
    assert _places(error.value) == (Place(str(path), line, column),)


def test_invalid_utf8_names_the_path_and_place(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_bytes(b"network:\n  nodes: {}\xff")
    with pytest.raises(Refused, match="cannot decode document as UTF-8") as error:
        read_model(path)
    assert _places(error.value) == (Place(str(path), 2, 12),)


@pytest.mark.parametrize("index", ["A[1][2]", "A[north]"])
def test_later_index_grammar_is_refused(tmp_path: Path, index: str) -> None:
    with pytest.raises(Refused) as error:
        load_text(tmp_path, f"network: {{links: {{w: {{ends: ['{index}', B]}}}}}}")
    assert _places(error.value)[0].line == 1


@pytest.mark.parametrize("body", ["other", "[other]"])
def test_later_held_reference_is_unsupported(tmp_path: Path, body: str) -> None:
    with pytest.raises(Refused, match="node.*reference"):
        load_text(tmp_path, f"network: {{nodes: {{a: {{nodes: {{e: {body}}}}}}}}}")


@pytest.mark.parametrize("ends", ["[sw, 'sw[2]']", "['sw[2]', sw]"])
def test_partial_end_overlap(tmp_path: Path, ends: str) -> None:
    model = load_text(
        tmp_path, f"network: {{nodes: {{sw: {{count: 3}}}}, links: {{w: {{ends: {ends}, capacity: 10}}}}}}"
    )
    assert set(_wires(model)) == {
        ("w", ("sw[1]", "sw[2]")),
        ("w", ("sw[2]", "sw[3]")),
    }
    assert len(model.links) == 2


def test_capacity_place_tracks_contributing_file(tmp_path: Path) -> None:
    a = tmp_path / "ends.yaml"
    b = tmp_path / "capacity.yaml"
    # Both numeric statements have the same line and column in different files.
    a.write_text(
        "network:\n  nodes: {A: {}, B: {}}\n  links: {a: {ends: [A, B],\n        metric:   7}}\n",
        encoding="utf-8",
    )
    b.write_text("network:\n  links:\n    a:\n        capacity: 5\n", encoding="utf-8")
    model = compose_files([a, b])
    assert _cell(model, model.links, 0, "capacity") == (5, Place(str(b), 4, 19))
    assert _cell(model, model.links, 0, "metric") == (7, Place(str(a), 4, 19))


def test_wire_end_indices_are_numeric(tmp_path: Path) -> None:
    model = load_text(
        tmp_path, "network: {nodes: {x: {count: 10}}, links: {w: {ends: ['x[10]', 'x[2]'], capacity: 10}}}"
    )
    assert _wires(model) == [("w", ("x[2]", "x[10]"))]


def test_integral_float_column_view(tmp_path: Path) -> None:
    model = load_text(tmp_path, "network: {nodes: {A: {}, B: {}}, links: {w: {ends: [A, B], capacity: 4.0}}}")
    capacity = model.links.column("capacity")
    assert isinstance(capacity, NumericColumn)
    assert capacity.path.tolist() == [NumberPath.BINARY64]
    assert capacity.decode([0]) == [4.0]
    assert type(capacity.decode([0])[0]) is float
    assert "capacity: 4.0" in write_model(model)


def test_nested_blueprint_reuses_its_retained_child_definition(tmp_path: Path) -> None:
    model = load_text(
        tmp_path,
        """blueprints:
  module: {nodes: {edge: {}}}
  building: {nodes: {floor: {blueprint: module}}}
network:
  nodes:
    main: {blueprint: building, nodes: {floor: {nodes: {annex: {blueprint: building}}}}}
""",
    )
    assert {row.address for row in model.nodes if row["is_leaf"]} == {
        "main/floor/edge",
        "main/floor/annex/floor/edge",
    }


@pytest.mark.parametrize(
    ("definitions", "instance", "cycle", "lines"),
    [
        ("  floor: {nodes: {annex: {blueprint: floor}}}\n", "floor", "floor -> floor", (2,)),
        (
            "  left: {nodes: {annex: {blueprint: right}}}\n  right: {nodes: {annex: {blueprint: left}}}\n",
            "left",
            "left -> right -> left",
            (2, 3),
        ),
        ("  floor: {nodes: {annex: {blueprint: floor}}}\n", None, "floor -> floor", (2,)),
    ],
)
def test_blueprint_cycles_are_in_the_definitions(
    tmp_path: Path, definitions: str, instance: str | None, cycle: str, lines: tuple[int, ...]
) -> None:
    use = "" if instance is None else f"network: {{nodes: {{main: {{blueprint: {instance}}}}}}}"
    with pytest.raises(Refused, match=f"blueprint cycle {cycle}") as error:
        load_text(tmp_path, "blueprints:\n" + definitions + use)
    assert tuple(place.line for place in _places(error.value)) == lines


@pytest.mark.parametrize(
    ("kind", "field", "value", "message", "error_type"),
    [
        ("nodes", "blueprint", "23", "must name a blueprint", Refused),
        ("nodes", "count", "2.5", "count that is not whole", Refused),
        ("nodes", "attrs", "[]", "attrs must be a map", Refused),
        ("nodes", "nodes", "true", "must name an address", Refused),
        ("nodes", "links", "true", "must name an address", Refused),
        ("nodes", "kind", "2", "undeclared field", Refused),
        ("links", "capacity", "4Gb/s", "capacity must be a finite number", Refused),
        ("links", "metric", "[2]", "metric must be a finite number", Refused),
        ("links", "count", "false", "count must be a number", Refused),
        ("links", "ends", "[A]", "ends must have two addresses", Refused),
        ("links", "ends", "['n[group 1 of size 0]', B]", "has size zero", Refused),
        ("links", "attrs", "[]", "attrs must be a map", Refused),
        ("demands", "rate", "false", "rate must be a finite number", Refused),
        ("demands", "priority", "1.5", "priority that is not whole", Refused),
        ("demands", "source", "false", "source must name an address", Refused),
        ("demands", "destination", "false", "destination must name an address", Refused),
        ("demands", "count", "2.5", "count that is not whole", Refused),
        ("demands", "attrs", "[]", "attrs must be a map", Refused),
        ("demands", "demands", "true", "must name an address", Refused),
    ],
)
def test_written_fields_checked_with_or_without_use(
    tmp_path: Path, kind: str, field: str, value: str, message: str, error_type: type[Refused]
) -> None:
    atom = f"{field}: {value}"
    if kind == "demands":
        # Demand records are top-level in this subset; a question can use them.
        good = {"source": "A", "destination": "B", "rate": "4"}
        good.pop(field, None)
        body = ", ".join([*(f"{k}: {v}" for k, v in good.items()), atom])
        declaration = f"network: {{nodes: {{A: {{}}, B: {{}}}}}}\ndemands: {{r: {{{body}}}}}\n"
        use = "questions: {fit: {type: placement, demands: r}}\n"
    else:
        if kind == "links" and field != "ends":
            atom = f"ends: [A, B], {atom}"
        body = f"    {kind}: {{r: {{{atom}}}}}\n"
        if kind == "links":
            body = "    nodes: {A: {}, B: {}}\n" + body
        declaration = "blueprints:\n  template:\n" + body
        use = "network: {nodes: {instance: {blueprint: template}}}\n"
    errors: list[tuple[tuple[Place, ...], str]] = []
    for text in (declaration, declaration + use):
        with pytest.raises(error_type, match=message) as error:
            load_text(tmp_path, text)
        assert type(error.value) is error_type
        places = _places(error.value)
        assert places[0].source == str(tmp_path / "model.yaml")
        assert places[0].line == declaration.count("\n")
        errors.append((places, str(error.value)))
    assert errors[0] == errors[1]


@pytest.mark.parametrize("unit", ["ns", "s"])
def test_numpy_duration_is_not_a_model_number(unit: Literal["ns", "s"]) -> None:
    def model_with(capacity: object) -> Model:
        return build_model(
            {
                "network": {
                    "nodes": {"A": {}, "B": {}},
                    "links": {"w": {"ends": ["A", "B"], "capacity": capacity}},
                }
            }
        )

    assert model_with(np.int64(3)).links[0]["capacity"] == 3
    with pytest.raises(Refused) as error:
        model_with(np.timedelta64(3, unit))
    assert _places(error.value) == (Place("<records#1>", key_path=("network", "links", "w", "capacity")),)


@pytest.mark.parametrize("malformed", ["A[north,west]", "A[bad name]", "A[north]/B[bad name]"])
def test_malformed_index_is_invalid_input(tmp_path: Path, malformed: str) -> None:
    text = f"network: {{links: {{w: {{ends: ['{malformed}', B]}}}}}}"
    with pytest.raises(Refused, match="invalid address step") as error:
        load_text(tmp_path, text)
    column = len("network: {links: {w: {ends: [") + 1
    assert _places(error.value) == (Place(str(tmp_path / "model.yaml"), 1, column),)


def test_producer_key_refusal_locates_the_key() -> None:
    with pytest.raises(Refused, match="invalid node name") as error:
        build_model({"network": {"nodes": {"a$b": {}}}})
    assert _places(error.value) == (Place("<records#1>", key_path=("network", "nodes", "a$b")),)


@pytest.mark.parametrize("line_break", ["\n", "\r", "\r\n", "\x85", "\u2028", "\u2029"])
def test_yaml_reader_breaks_in_error_locations(tmp_path: Path, line_break: str) -> None:
    with pytest.raises(Refused, match="control characters are not allowed") as error:
        load_text(tmp_path, f"network:{line_break}  nodes: {{}}\x00")
    assert _places(error.value) == (Place(str(tmp_path / "model.yaml"), 2, 12),)


class _Role(Enum):
    LEAF = auto()


class _PlainRack(Enum):
    RACK = "rack"


def test_plain_enum_capacity_is_refused_beside_int_enum() -> None:
    def model_with(capacity: object) -> Model:
        return build_model(
            {
                "network": {
                    "nodes": {"A": {}, "B": {}},
                    "links": {"w": {"ends": ["A", "B"], "capacity": capacity}},
                }
            }
        )

    assert model_with(_Count.TWO).links[0]["capacity"] == 2
    with pytest.raises(Refused) as error:
        model_with(_Role.LEAF)
    assert _places(error.value) == (Place("<records#1>", key_path=("network", "links", "w", "capacity")),)


def test_plain_enum_key_is_refused_beside_text_enum() -> None:
    def model_with(key: Enum) -> Model:
        return build_model({"network": {"nodes": {key: {"count": 2}}}})

    assert [row.address for row in model_with(_LongName.RACK).nodes] == ["rack[1]", "rack[2]"]
    with pytest.raises(Refused) as error:
        model_with(_PlainRack.RACK)
    assert _places(error.value) == (Place("<records#1>", key_path=("network", "nodes")),)


@pytest.mark.parametrize(
    ("step", "reference_rule", "record_rule"),
    [
        ("n[1]", None, None),
        ("n[1..2]", None, None),
        ("n[north]", "name-does-not-resolve", "name-does-not-resolve"),
        ("n[1][2]", "index-arity", "index-arity"),
        ("n[north][*]", "index-arity", "index-arity"),
        ("n[*]", "type", "invalid-name"),
        ("n[north,west]", "type", "invalid-name"),
        ("n[bad name]", "type", "invalid-name"),
        ("n[]", "type", "invalid-name"),
    ],
)
def test_indexed_step_across_all_input_routes(
    tmp_path: Path, step: str, reference_rule: str | None, record_rule: str | None
) -> None:
    path = tmp_path / "model.yaml"
    end_prefix = "  links: {w: {ends: ["
    ref = "network:\n  nodes: {n: {count: 2}, z: {}}\n" + f"{end_prefix}'{step}', z], capacity: 10}}}}\n"
    if reference_rule is None:
        nodes = ["n[1]", "n[2]"] if ".." in step else ["n[1]"]
        assert _wires(load_text(tmp_path, ref)) == [("w", (node, "z")) for node in nodes]
    else:
        with pytest.raises(Refused) as error:
            load_text(tmp_path, ref)
        assert error.value.refusals[0].rule == reference_rule
        assert _places(error.value) == (Place(str(path), 3, len(end_prefix) + 1),)
    family = "network:\n  nodes: {n: {count: 2}}\n"
    texts = (
        f"network:\n  nodes: {{n: {{count: 2}}, '{step}': {{attrs: {{side: west}}}}}}",
        family + f"  'nodes.{step}.attrs.side': west",
    )
    for text in texts:
        if record_rule is None:
            tags = load_text(tmp_path, text).nodes.column("attrs.side").decode([0, 1])
            assert tags == ["west", "west" if ".." in step else Absent()]
        else:
            with pytest.raises(Refused) as error:
                load_text(tmp_path, text)
            assert error.value.refusals[0].rule == record_rule
            assert error.value.refusals[0].places[0].source == str(path)


@pytest.mark.parametrize("value", [{}, [], [{}]])
def test_blueprint_reference_requires_a_name(value: object) -> None:
    with pytest.raises(Refused, match="must name a blueprint") as error:
        build_model({"blueprints": {"a": {"blueprint": value}}})
    assert error.value.refusals[0].rule == "type"
    assert _places(error.value) == (Place("<records#1>", key_path=("blueprints", "a", "blueprint")),)


@pytest.mark.parametrize(
    "template",
    [
        "blueprints: {a: {nodes: {child: {blueprint: VALUE}}}}",
        "blueprints: {a: {links: {child: {blueprint: VALUE}}}}",
        "network: {nodes: {child: {blueprint: VALUE}}}",
    ],
)
@pytest.mark.parametrize("value", ["{x: y}", "[]", "[{}]"])
def test_nested_blueprint_reference_reports_the_value(tmp_path: Path, template: str, value: str) -> None:
    text = template.replace("VALUE", value)
    with pytest.raises(Refused, match="must name a blueprint") as error:
        load_text(tmp_path, text)
    assert error.value.refusals[0].rule == "type"
    assert _places(error.value) == (Place(str(tmp_path / "model.yaml"), 1, text.index(value) + 1),)


@pytest.mark.parametrize("value", [5, [], {}, [{}]])
def test_invalid_blueprint_does_not_hide_unresolved_references(value: object) -> None:
    definitions = {
        "a": {"nodes": {"c": {"blueprint": value}, "d": {"blueprint": "missing"}}},
        "b": {"blueprint": "other"},
    }
    with pytest.raises(Refused) as error:
        build_model({"blueprints": definitions})
    assert [(r.rule, r.places[0].key_path) for r in error.value.refusals] == [
        ("name-does-not-resolve", ("blueprints", "a", "nodes", "d", "blueprint")),
        ("name-does-not-resolve", ("blueprints", "b", "blueprint")),
        ("type", ("blueprints", "a", "nodes", "c", "blueprint")),
    ]


def test_invalid_blueprint_spelling_keeps_both_diagnostics() -> None:
    with pytest.raises(Refused) as error:
        build_model({"blueprints": {"a": {"blueprint": "bad name"}}})
    assert [r.rule for r in error.value.refusals] == ["name-does-not-resolve", "type"]


def test_unused_blueprint_requires_resolved_definition_name(tmp_path: Path) -> None:
    text = "blueprints:\n  lib: {nodes: {x: {blueprint: nosuch}}}\n"
    with pytest.raises(Refused, match="unknown blueprint 'nosuch'") as error:
        load_text(tmp_path, text)
    column = text.splitlines()[1].index("nosuch") + 1
    assert _places(error.value) == (Place(str(tmp_path / "model.yaml"), 2, column),)

    first = tmp_path / "a.yaml"
    first.write_text(text, encoding="utf-8")
    second = tmp_path / "b.yaml"
    second.write_text("blueprints: {nosuch: {nodes: {edge: {}}}}", encoding="utf-8")
    assert list(compose_files([first, second]).nodes) == []


def test_nested_definition_cycle_does_not_need_an_instance(tmp_path: Path) -> None:
    definitions = """blueprints:
  lib:
    nodes:
      first:
        nodes:
          second: {blueprint: lib}
"""
    errors: list[tuple[str, tuple[Place, ...]]] = []
    for instance in ("", "network: {nodes: {a: {blueprint: lib}}}\n"):
        with pytest.raises(Refused, match="blueprint cycle lib -> lib") as error:
            load_text(tmp_path, definitions + instance)
        errors.append((str(error.value), _places(error.value)))
    assert errors[0] == errors[1]
    assert errors[0][1] == (Place(str(tmp_path / "model.yaml"), 6, 31),)


def test_instance_requires_resolved_blueprint_name(tmp_path: Path) -> None:
    text = "network: {nodes: {A: {blueprint: nosuch}}}"
    with pytest.raises(Refused, match="unknown blueprint 'nosuch'") as error:
        load_text(tmp_path, text)
    assert _places(error.value) == (Place(str(tmp_path / "model.yaml"), 1, text.index("nosuch") + 1),)

    definitions = tmp_path / "blueprints.yaml"
    definitions.write_text("blueprints: {nosuch: {nodes: {edge: {}}}}", encoding="utf-8")
    model = compose_files([tmp_path / "model.yaml", definitions])
    assert [node.address for node in model.nodes if node["is_leaf"]] == ["A/edge"]


@pytest.mark.parametrize(
    ("text", "control"),
    [
        ("network:\n  nodes: {A: {attrs: {k: '$x'}}}", "leaf"),
        (
            "network: {nodes: {A: {}, B: {}}}\n"
            "domains: {net: {nodes: '**', forwarding: {routing: '$x'}}}\n"
            "demands: {d: {source: A, destination: B, rate: 1}}\n"
            "questions: {fit: {type: placement, demands: d}}",
            "shortest_paths",
        ),
        ("network: {nodes: {A: {}, B: {}}, links: {w: {ends: [A, B], capacity: '$x'}}}", "4"),
        ("network: {nodes: {A: {}, B: {}}}\ndemands: {d: {source: A, destination: B, rate: '$x'}}", "1"),
    ],
    ids=["attr", "forwarding", "capacity", "rate"],
)
def test_variable_values_refuse_at_their_place(tmp_path: Path, text: str, control: str) -> None:
    load_text(tmp_path, text.replace("'$x'", control), "control.yaml")
    with pytest.raises(Refused, match=r"unbound variable \$x") as error:
        load_text(tmp_path, text)
    before = text.split("'$x'", 1)[0]
    assert _places(error.value) == (
        Place(str(tmp_path / "model.yaml"), before.count("\n") + 1, len(before.rsplit("\n", 1)[-1]) + 1),
    )


def test_place_and_numeric_paths(tmp_path: Path) -> None:
    source = tmp_path / "model.yaml"
    model = load_text(
        tmp_path,
        """network:
  nodes: {a: {}, b: {}}
  links:
    f: {ends: [a, b], capacity: 0.125}
    i: {ends: [a, b], capacity: 9223372036854775807}
    u: {ends: [a, b], capacity: 10}
    w: {ends: [a, b], capacity: 9223372036854775808}
    z: {ends: [a, b], capacity: 0}
""",
    )
    column = model.links.column("capacity")
    assert isinstance(column, NumericColumn)
    assert column.path.tolist() == [2, 1, 1, 3, 1]
    assert column.state.tolist() == [1, 1, 1, 1, 1]
    assert column.ints.tolist() == [0, 9223372036854775807, 10, 0, 0]
    assert column.floats.tolist() == [0.125, 0, 0, 0, 0]
    assert column.exact == {3: 9223372036854775808}
    assert column.decode([4, 3, 2, 1, 0]) == [0, 9223372036854775808, 10, 9223372036854775807, 0.125]
    assert model.place(int(column.place[2])).key_path == ("network", "links", "u", "capacity")
    assert model.place(int(column.place[3])) == Place(
        str(source), 7, 33, ("network", "links", "w", "capacity")
    )
    with pytest.raises(ValueError):
        column.ints.flags.writeable = True
    with pytest.raises(ValueError):
        model.links.coordinates.family[0] = 0
    assert model.links.column("attrs.never-written").decode([0, 3]) == [Absent(), Absent()]
    assert model.links.column("metric").decode([0, 3]) == [Absent(), Absent()]
    assert model.links.effective("metric").value.decode([0, 3]) == [1, 1]


def test_permutation_keeps_containment_and_count_ranks() -> None:
    model = build_model(
        {"network": {"nodes": {"Z": {}, "t": {}, "S": {"nodes": {"z": {}, "m": {"count": 10}}}}}}
    )
    nodes = model.nodes
    assert nodes.address([0, 1, 2, 10, 11, 12, 13]) == ["S", "S/m[1]", "S/m[2]", "S/m[10]", "S/z", "Z", "t"]
    assert nodes.column("holder").decode([0, 2, 10, 12]) == [Absent(), "S", "S", Absent()]
    assert nodes.column("holder").place[[0, 12]].tolist() == [-1, -1]
    assert nodes.column("subtree_end").decode([0, 2, 10, 12]) == [12, 3, 11, 13]
    assert nodes.coordinates.coord[[0, 2, 10, 12]].tolist() == [[0], [2], [10], [0]]
    assert nodes.coordinates.coord_kind[[0, 2, 10, 12]].tolist() == [[0], [1], [1], [0]]
    assert nodes.coordinates.coord_rank[[0, 2, 10, 12]].tolist() == [[-1], [1], [9], [-1]]
    families = [nodes.families[int(i)] for i in nodes.coordinates.family[[0, 2, 10, 12]]]
    assert [(family.pattern, family.arity, family.columns) for family in families] == [
        ("S", 0, ()),
        ("S/m", 1, ()),
        ("S/m", 1, ()),
        ("Z", 0, ()),
    ]


def test_unused_blueprint_literal_conflict(tmp_path: Path) -> None:
    a, b = tmp_path / "one.yaml", tmp_path / "two.yaml"
    a.write_text("blueprints:\n  pair: {links: {l: {capacity: 5}}}\n", encoding="utf-8")
    b.write_text("blueprints:\n  pair: {links: {l: {capacity: 6}}}\n", encoding="utf-8")
    assert len(read_model(a).links) == 0
    with pytest.raises(Refused) as error:
        compose_files([a, b])
    (refusal,) = error.value.refusals
    assert refusal.rule == "stated-twice"
    assert refusal.places == (
        Place(str(a), 2, 32, ("blueprints", "pair", "links", "l", "capacity")),
        Place(str(b), 2, 32, ("blueprints", "pair", "links", "l", "capacity")),
    )
    b.write_text(a.read_text(encoding="utf-8"), encoding="utf-8")
    assert compose_files([a, b]) == compose_files([b, a]) == read_model(a)


def test_agreement_of_resolved_link_ends_in_two_files(tmp_path: Path) -> None:
    one, two = tmp_path / "one.yaml", tmp_path / "two.yaml"
    one.write_text(
        "network: {nodes: {A: {}, B: {}}, links: {w: {ends: [A, B], capacity: 10}}}", encoding="utf-8"
    )
    two.write_text("network: {links: {w: {ends: [/B, /A], capacity: 10}}}", encoding="utf-8")
    model = compose_files([one, two])
    assert model == compose_files([two, one]) == read_model(one)
    assert _wires(model) == [("w", ("A", "B"))]
    assert load_text(tmp_path, write_model(model)) == model
    assert model.links.link_rows([("w", "B", "A"), ("w", "A", "B")]).tolist() == [0, 0]
    with pytest.raises(Refused) as error:
        model.links.link_rows([("w", "A", "C"), ("missing", "A", "B")])
    assert [r.elements for r in error.value.refusals] == [("w (A, C)",), ("missing (A, B)",)]


def test_written_refusals_keep_independent_faults(tmp_path: Path) -> None:
    path = tmp_path / "model.yaml"
    text = (
        "network:\n"
        "  nodes: {bad: {attrs: {tag: null}}, a: {}, b: {}}\n"
        "  links:\n"
        "    l: {ends: [a, b], metric: 1.5, capacity: 10}\n"
        "    missing: {ends: [a, nowhere], capacity: 10}\n"
    )
    with pytest.raises(Refused) as error:
        load_text(tmp_path, text)
    assert [(r.rule, r.places) for r in error.value.refusals] == [
        ("null", (Place(str(path), 2, 30, ("network", "nodes", "bad", "attrs", "tag")),)),
        ("range", (Place(str(path), 4, 31, ("network", "links", "l", "metric")),)),
    ]
    with pytest.raises(Refused) as instance:
        load_text(tmp_path, text.replace("null", "blue").replace("1.5", "1"))
    assert [r.elements for r in instance.value.refusals] == [("nowhere",)]
    model = load_text(tmp_path, text.replace("null", "blue").replace("1.5", "1").replace("nowhere", "b"))
    assert _wires(model) == [("l", ("a", "b")), ("missing", ("a", "b"))]


def test_held_link_refusal_uses_value_mark(tmp_path: Path) -> None:
    text = (
        "# Model fragment\nnetwork:\n  nodes:\n    DC1: {}\n"
        "    A: {}\n  links:\n"
        "    dc1-pop1: {ends: [A, DC1], links: {edge: {ends: [A, PoP1], capacity: 10}}}\n"
    )
    with pytest.raises(Refused) as error:
        load_text(tmp_path, text)
    (refusal,) = error.value.refusals
    assert refusal.rule == "name-does-not-resolve"
    assert refusal.places == (
        Place(
            str(tmp_path / "model.yaml"),
            7,
            text.splitlines()[6].index("PoP1") + 1,
            ("network", "links", "dc1-pop1", "links", "edge", "ends", Index(1)),
        ),
    )
    model = load_text(tmp_path, text.replace("PoP1", "DC1"))
    assert _wires(model) == [("dc1-pop1", ("A", "DC1")), ("dc1-pop1/edge", ("A", "DC1"))]


def test_multiple_producer_documents_have_distinct_places() -> None:
    first = {"network": {"links": {"l": {"capacity": 6}}}}
    second: dict[str, object] = {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"l": {"ends": ["a", "b"], "capacity": 4}}}
    }
    with pytest.raises(Refused) as error:
        compose_records(first, second)
    (refusal,) = error.value.refusals
    assert refusal.rule == "stated-twice"
    assert refusal.places == tuple(
        Place(f"<records#{i}>", key_path=("network", "links", "l", "capacity")) for i in (1, 2)
    )
    assert _wires(
        compose_records(
            first, {"network": {"nodes": {"a": {}, "b": {}}, "links": {"l": {"ends": ["a", "b"]}}}}
        )
    ) == [
        ("l", ("a", "b")),
    ]


@pytest.mark.parametrize("text", ["yes", "on", "012", "1:20", "1_000", "1e2", "1e3", "0o12"])
def test_yaml_version_dependent_scalars(tmp_path: Path, text: str) -> None:
    source = "network: {nodes: {a: {attrs: {label: " + text + "}}}}"
    with pytest.raises(Refused) as error:
        load_text(tmp_path, source)
    (refusal,) = error.value.refusals
    assert refusal.rule == "type"
    assert refusal.places[0].key_path == ("network", "nodes", "a", "attrs", "label")
    model = load_text(tmp_path, source.replace(text, repr(text)))
    assert model.nodes.column("attrs.label").decode([0]) == [text]
    assert load_text(tmp_path, write_model(model)) == model


def test_differing_grouped_expansions_are_stated_twice() -> None:
    first = {
        "network": {"nodes": {"a": {"attrs.zone": "west"}, "b": {"attrs.zone": "east"}}},
        "domains": {"d": {"expand": {"vars": [{"col": {"nodes": "a", "group_by": "attrs.zone"}}]}}},
    }
    same = {"domains": first["domains"]}
    model = compose_records(first, same)
    assert model.domains.address(range(len(model.domains))) == ["d[west]"]

    other = {"domains": {"d": {"expand": {"vars": [{"col": {"nodes": "b", "group_by": "attrs.zone"}}]}}}}
    with pytest.raises(Refused) as error:
        compose_records(first, other)
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert issue.places == tuple(
        Place(f"<records#{number}>", key_path=("domains", "d", "expand")) for number in (1, 2)
    )


def test_producer_written_siblings_are_checked() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {
                    "nodes": {"a": {"attrs": {"bad": None}}, "b": {"count": -1}},
                }
            }
        )
    assert [(refusal.rule, refusal.places) for refusal in error.value.refusals] == [
        ("missing-rule", (Place("<records#1>", key_path=("network", "nodes", "b", "count")),)),
        ("null", (Place("<records#1>", key_path=("network", "nodes", "a", "attrs", "bad")),)),
    ]
    assert build_model(
        {"network": {"nodes": {"a": {"attrs": {"bad": False}}, "b": {"count": 0}}}}
    ).nodes.address([0]) == ["a"]


def test_node_and_link_families_can_share_a_name(tmp_path: Path) -> None:
    model = load_text(
        tmp_path,
        """network:
  nodes:
    H:
      count: 2
      nodes: {x: {}, y: {}}
      links: {x: {count: 2, ends: [x, y], capacity: 10}}
  links: {z: {ends: ['H[2]/x', 'H[1]/y'], capacity: 10}}
""",
    )
    assert _wires(model) == [
        ("H[1]/x[1]", ("H[1]/x", "H[1]/y")),
        ("H[1]/x[2]", ("H[1]/x", "H[1]/y")),
        ("H[2]/x[1]", ("H[2]/x", "H[2]/y")),
        ("H[2]/x[2]", ("H[2]/x", "H[2]/y")),
        ("z", ("H[1]/y", "H[2]/x")),
    ]
    assert model.link_members.column("node_holder").decode([0, 1, 2, 3, 4]) == [
        "H[1]",
        "H[1]",
        "H[2]",
        "H[2]",
        Absent(),
    ]
    with pytest.raises(Refused, match=r"'H\[2\]/x\[1\]' names no record"):
        load_text(tmp_path, write_model(model).replace("H[2]/x", "H[2]/x[1]"))


def test_units_in_force_are_the_stated_ones_or_the_defaults() -> None:
    def force(units: dict[str, str]) -> tuple[str, str, str]:
        found = build_model({"units": units, "network": {"nodes": {"a": {}}}}).units
        return found.effective_rate, found.effective_length, found.effective_time

    assert force({}) == ("Gb/s", "km", "s")
    assert force({"rate": "Tb/s", "length": "m", "time": "ms"}) == ("Tb/s", "m", "ms")
