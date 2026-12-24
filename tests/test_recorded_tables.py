"""Recorded rows, their capture condition and their delivery through a target."""

from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import pytest
from _case_labels import trace_labels
from _model_yaml import model_yaml
from _netgraph import netgraph_replay

import netlab_model as n


def _diamond(repair: bool = False) -> dict[str, Any]:
    links = {"sb": ["s", "b"], "sc": ["s", "c"], "bt": ["b", "t"], "ct": ["c", "t"]}
    rows = [
        {"node": "s", "domain": "net", "destination": "t", "next_hops": [{"link": "sb"}, {"link": "sc"}]},
        {"node": "b", "domain": "net", "destination": "t", "next_hops": [{"link": "bt"}]},
        {"node": "c", "domain": "net", "destination": "t", "next_hops": [{"link": "ct"}]},
        {"node": "t", "domain": "net", "destination": "t", "action": "receive"},
    ]
    doc: dict[str, Any] = {
        "units": {"resolution": 1},
        "network": {
            "nodes": {name: {"local_repair": repair} for name in "sbct"},
            "links": {name: {"ends": ends, "capacity": 10} for name, ends in links.items()},
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths"},
                "drain": {"hard": "exclude", "soft": "last_resort"},
            }
        },
        "demands": {"d": {"source": "s", "destination": "t", "rate": 10}},
        "questions": {
            "fit": {"type": "placement", "demands": "d", "forwarding": {"table": "installed"}},
            "fresh": {"type": "placement", "demands": "d"},
        },
    }
    doc["results"] = {"installed": {"model": {}, "forwarding": rows}}
    return doc


def _seal(doc: dict[str, Any]) -> None:
    digest = n.view_digest(n.build_model({k: v for k, v in doc.items() if k != "results"}))
    for record in doc["results"].values():
        record.setdefault("model", {})["digest"] = digest


def _doors(doc: dict[str, Any], tmp_path: Path) -> tuple[n.Model, n.Model]:
    path = tmp_path / "capture.yaml"
    path.write_text(model_yaml(doc, sort_keys=False))
    return n.build_model(doc), n.read_model(path)


def _answer(model: n.Model, name: str = "fit") -> n.Answer[n.Study]:
    request = n.ask(model, name)
    return n.attach(model, request, netgraph_replay(request))


def _amounts(study: n.Study, case: int, *fields: str) -> list[object]:
    amounts: list[object] = []
    for field in fields:
        value = study.value(field, case)
        assert isinstance(value, list) and len(value) == 1
        amounts.append(value[0])
    return amounts


def _loads(model: n.Model, study: n.Study, case: int) -> dict[tuple[str, str], object]:
    result: dict[tuple[str, str], object] = {}
    for wire, loads in zip(
        model.links.addresses, study.loads(case, rows=range(len(model.links))), strict=True
    ):
        result.update({(wire, model.nodes.addresses[int(node)]): amount for node, amount in loads.items()})
    return result


def test_grouped_leaves_keep_tree_order_when_replay_walk_uses_addresses(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "units": {"resolution": 1},
        "network": {
            "nodes": {
                name: {"attrs": {"g": group}}
                for name, group in (("x1", "last"), ("x2", "first"), ("y1", "last"), ("y2", "first"))
            },
            "links": {
                "one": {"ends": ["x1", "y1"], "capacity": 10},
                "two": {"ends": ["x2", "y2"], "capacity": 3},
            },
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {
            "d": {
                "source": {"nodes": ["x1", "x2"], "group_by": "attrs.g"},
                "destination": {"nodes": ["y1", "y2"], "group_by": "attrs.g"},
                "mode": "combine",
                "group_mode": "per_group",
                "rate": 20,
            }
        },
        "questions": {
            "fit": {"type": "placement", "demands": "d", "forwarding": {"table": "installed"}},
            "fresh": {"type": "placement", "demands": "d"},
        },
        "results": {
            "installed": {
                "model": {},
                "forwarding": [
                    row
                    for x, y, link in (("x1", "y1", "one"), ("x2", "y2", "two"))
                    for row in (
                        {"node": x, "domain": "net", "destination": y, "next_hops": [{"link": link}]},
                        {"node": y, "domain": "net", "destination": y, "action": "receive"},
                    )
                ],
            }
        },
    }
    _seal(doc)
    for model in _doors(doc, tmp_path):
        recorded = n.ask(model, "fit")
        fresh = n.ask(model, "fresh")
        assert fresh.solver == "netgraph"
        assert model.nodes.address(recorded.pairs.source) == ["x1", "x2"]
        assert recorded.pairs.expansion == (1, 0)
        expected = (n.Leaf(0, 0, (1,), (3,)), n.Leaf(0, 1, (0,), (2,)))
        study = n.attach(model, recorded, netgraph_replay(recorded)).studies[0]
        assert fresh.leaves == study.leaves == expected
        assert study.pairs == ((("x2",), ("y2",)), (("x1",), ("y1",)))
        assert study.leaf_value("offered", 0) == [10, 10]
        assert study.leaf_value("delivered", 0) == [3, 10]
        assert study.leaf_value("admitted", 0) == [3, 10]
        assert study.leaf_value("unadmitted", 0) == [7, 0]
        assert study.leaf_value("lost_capacity", 0) == [0, 0]
        assert study.value("delivered", 0) == [13]
        with pytest.raises(AttributeError, match="pair_value"):
            getattr(study, "pair_value")

    doc["results"]["installed"]["offers"] = {
        "q": 1,
        "rows": [
            {"demand": "d", "expansion": i, "sources": [{"node": source, "units": units}]}
            for i, source, units in ((0, "x2", 3), (1, "x1", 10))
        ],
    }
    _seal(doc)
    for model in _doors(doc, tmp_path):
        study = _answer(model).studies[0]
        assert study.leaf_value("offered", 0) == study.leaf_value("delivered", 0) == [3, 10]
        assert [(row.leaf, row.units["delivered"], row.context) for row in study.delivery(0)] == [
            (study.leaves[0], 3, study.context(0)),
            (study.leaves[1], 10, study.context(0)),
        ]
        with pytest.raises(ValueError, match="^no quantity 'nonsense'$"):
            study.leaf_value("nonsense", 0)
        with pytest.raises(ValueError, match="no quantity 'admitted'"):
            study.leaf_value("admitted", 0)


def test_flat_expansion_has_five_leaf_deliveries_before_and_after_cut(tmp_path: Path) -> None:
    targets = [f"t{i}" for i in range(5)]
    doc: dict[str, Any] = {
        "units": {"resolution": 1},
        "network": {
            "nodes": {name: {"local_repair": False} for name in ("s", "h", *targets)},
            "links": {
                "trunk": {"ends": ["s", "h"], "capacity": 20},
                "tail0": {"ends": ["h", "t0"], "capacity": 6},
                "tail4": {"ends": ["h", "t4"], "capacity": 2},
                "direct": {"ends": ["s", "t3"], "capacity": 3},
            },
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {"d": {"source": "s", "destination": targets, "mode": "pairwise", "rate": 30}},
        "failures": {"cut": {"links": "trunk"}},
        "questions": {
            "fit": {
                "type": "placement",
                "demands": "d",
                "failures": "cut",
                "forwarding": {"table": "installed"},
            },
            "fresh": {"type": "placement", "demands": "d", "failures": "cut"},
        },
        "results": {"installed": {"model": {}, "forwarding": []}},
    }
    rows = doc["results"]["installed"]["forwarding"]
    for destination in targets:
        rows.append({"node": destination, "domain": "net", "destination": destination, "action": "receive"})
        first = {"t0": "trunk", "t4": "trunk", "t3": "direct"}.get(destination)
        rows.append(
            {"node": "s", "domain": "net", "destination": destination}
            | ({"action": "drop"} if first is None else {"next_hops": [{"link": first}]})
        )
        if first == "trunk":
            rows.append(
                {
                    "node": "h",
                    "domain": "net",
                    "destination": destination,
                    "next_hops": [{"link": "tail" + destination[1:]}],
                }
            )
    _seal(doc)
    for model in _doors(doc, tmp_path):
        fresh = n.ask(model, "fresh")
        assert fresh.solver == "netgraph"
        assert model.links.address(fresh.studies[0].cases.links.targets_at(1)) == ["trunk"]
        study = _answer(model).studies[0]
        assert fresh.leaves == study.leaves
        assert [
            (leaf.demand, leaf.expansion, model.nodes.address(leaf.destination)) for leaf in study.leaves
        ] == [(0, i, [name]) for i, name in enumerate(targets)]
        # Six per leaf. Two tails share an uncongested trunk; two destinations
        # have no path, and the 3-unit direct wire does not use the trunk.
        assert study.leaf_value("offered", 0) == study.leaf_value("offered", 1) == [6] * 5
        assert study.leaf_value("delivered", 0) == [6, 0, 0, 3, 2]
        assert study.leaf_value("delivered", 1) == [0, 0, 0, 3, 0]
        assert study.value("delivered", 0) == [11]
        assert study.value("delivered", 1) == [3]
        assert study.leaf_value("lost_path", 0) == [0, 6, 6, 0, 0]
        assert study.leaf_value("lost_path", 1) == [6, 6, 6, 0, 6]

    doc["questions"]["fit"].update(iterations=2, seed=3)
    for model in _doors(doc, tmp_path):
        study = _answer(model).studies[0]
        assert study.kind == "drawn" and study.occurrences == (0, 2)
        assert trace_labels(model, study.cases) == (None, (0, 0, (("cut", "trunk"),)))
        assert study.leaf_value("delivered", 1) == [0, 0, 0, 3, 0]


@pytest.mark.parametrize(("repair", "effect"), [(False, "down"), (True, "down"), (True, "drop")])
def test_installed_capture_on_every_single_link_case(tmp_path: Path, repair: bool, effect: str) -> None:
    doc = _diamond(repair)
    links = doc["network"]["links"]
    doc["failures"] = {name: {"links": name, "effect": effect} for name in links}
    for question in doc["questions"].values():
        question["failures"] = list(links)
    _seal(doc)
    for model in _doors(doc, tmp_path):
        installed = n.ask(model, "fit")
        fresh = n.ask(model, "fresh")
        assert fresh.solver == "netgraph" and fresh.forwarding is None
        assert [s.name for s in installed.studies] == [s.name for s in fresh.studies]
        assert [p.admission for p in fresh.forwarding_models] == ["controlled"]
        assert fresh.network.node_local_repair == (repair,) * 4
        sender = {"sb": "s", "sc": "s", "bt": "b", "ct": "c"}
        for study, spec in zip(_answer(model).studies, fresh.studies, strict=True):
            broken = spec.name
            assert broken is not None
            expected = dict.fromkeys(links, 5)
            if broken in ("bt", "ct"):
                expected[broken] = 0
            elif broken == "sb":
                expected.update(sb=0, bt=0)
                if repair and effect == "down":
                    expected.update(sc=10, ct=10)
            else:
                expected.update(sc=0, ct=0)
                if repair and effect == "down":
                    expected.update(sb=10, bt=10)
            got = expected["bt"] + expected["ct"]
            assert _amounts(study, 0, "offered", "admitted", "delivered") == [10, 10, 10]
            assert _amounts(study, 1, "offered", "admitted", "delivered", "lost_path") == [
                10,
                10,
                got,
                10 - got,
            ]
            assert study.table(1) == "installed"
            zero = {(wire, node): 0 for wire, link in links.items() for node in link["ends"]}
            assert _loads(model, study, 0) == zero | {(wire, sender[wire]): 5 for wire in links}
            assert _loads(model, study, 1) == zero | {
                (wire, sender[wire]): value for wire, value in expected.items()
            }
            cases = spec.cases
            relation = cases.links if effect == "down" else cases.drop_links
            assert model.links.address(relation.targets_at(1)) == [broken]
        # Forwarding installed from the healthy recipe has the same
        # injection and the same directed loads shown above for each case.


def test_hard_and_soft_drains_of_one_direction(tmp_path: Path) -> None:
    doc = _diamond()
    doc["maintenance"] = {"work": {"select": {"links": "bt", "from": "b"}, "phases": [{"drain": "hard"}]}}
    for question in doc["questions"].values():
        question["maintenance"] = ["work"]
    _seal(doc)
    for model in _doors(doc, tmp_path):
        base, drained = _answer(model).studies
        assert _amounts(base, 0, "delivered") == [10]
        assert _amounts(drained, 0, "admitted", "delivered", "lost_path") == [10, 5, 5]
        loads = _loads(model, drained, 0)
        assert tuple(loads[k] for k in (("sb", "s"), ("sc", "s"), ("bt", "b"), ("ct", "c"))) == (5, 5, 0, 5)
        fresh = n.ask(model, "fresh")
        assert fresh.solver == "netgraph"
        assert fresh.states[1].exclude.edges == ((0, 0),)
        assert not fresh.states[1].exclude.links
        # Fresh installs only s-c-t, so it sends all 10 there.
    doc["maintenance"]["work"]["phases"] = [{"drain": "soft"}]
    _seal(doc)
    for model in _doors(doc, tmp_path):
        assert [_amounts(s, 0, "delivered") for s in _answer(model).studies] == [[10], [10]]


@pytest.mark.parametrize(
    ("weights", "rate", "expected"), [((1, 3), 1, (0, 1)), ((0, 0), 1, (0, 0)), ((3, 3), 1, (1, 0))]
)
def test_highest_averages_and_all_zero(
    tmp_path: Path, weights: tuple[int, int], rate: int, expected: tuple[int, int]
) -> None:
    doc = _diamond()
    doc["domains"]["net"]["forwarding"]["admission"] = "none"
    doc["demands"]["d"]["rate"] = rate
    hops = doc["results"]["installed"]["forwarding"][0]["next_hops"]
    for hop, weight in zip(hops, weights, strict=True):
        hop["weight"] = weight
    hops.reverse()
    _seal(doc)
    for model in _doors(doc, tmp_path):
        study = _answer(model).studies[0]
        assert _amounts(study, 0, "offered", "delivered", "lost_path") == [
            rate,
            sum(expected),
            rate - sum(expected),
        ]
        loads = _loads(model, study, 0)
        assert (loads["sb", "s"], loads["sc", "s"]) == expected


def _offer_rows() -> dict[str, Any]:
    doc = _diamond()
    doc["demands"]["d"].update({"destination": ["c", "b"], "mode": "pairwise"})
    table = doc["results"]["installed"]
    table["forwarding"] = [
        {"node": "s", "domain": "net", "destination": d, "next_hops": [{"link": "s" + d}]} for d in "cb"
    ] + [{"node": d, "domain": "net", "destination": d, "action": "receive"} for d in "cb"]
    table["offers"] = {
        "q": "1/1",
        "rows": [
            {"demand": "d", "expansion": i, "sources": [{"node": "s", "units": units}]}
            for i, units in ((1, 5), (0, 2))
        ],
    }
    return doc


@pytest.mark.parametrize("reverse", [False, True])
def test_offers_use_canonical_expansion_and_preserve_zero(tmp_path: Path, reverse: bool) -> None:
    doc = _offer_rows()
    if reverse:
        doc["network"]["nodes"] = dict(reversed(doc["network"]["nodes"].items()))
        doc["demands"]["d"]["destination"].reverse()
    _seal(doc)
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        assert request.pairs.expansion == (0, 1)
        assert model.nodes.address(request.pairs.target) == ["b", "c"]
        study = _answer(model).studies[0]
        assert study.leaf_value("offered", 0) == [2, 5]
        assert study.leaf_value("delivered", 0) == [2, 5]
        loads = _loads(model, study, 0)
        assert (loads["sb", "s"], loads["sc", "s"]) == (2, 5)
    doc["results"]["installed"]["offers"]["rows"][1]["sources"][0]["units"] = 0
    for model in _doors(doc, tmp_path):
        assert _answer(model).studies[0].leaf_value("delivered", 0) == [0, 5]


def test_recorded_leaf_offer_can_exceed_int64(tmp_path: Path) -> None:
    doc = _offer_rows()
    doc["results"]["installed"]["offers"]["rows"][1]["sources"][0]["units"] = 2**63
    doc["network"]["links"]["sb"]["capacity"] = 1
    _seal(doc)
    for model in _doors(doc, tmp_path):
        study = _answer(model).studies[0]
        assert study.leaf_value("offered", 0) == [2**63, 5]
        assert study.leaf_value("delivered", 0) == [1, 5]
        assert study.leaf_value("dropped", 0) == [2**63 - 1, 0]
        assert study.value("offered", 0) == [2**63 + 5]


def test_from_carries_a_recorded_capture_and_its_offers(tmp_path: Path) -> None:
    doc = _offer_rows()
    doc["failures"] = {"cut": {"links": "sc"}}
    doc["questions"]["kept"] = {
        "type": "placement",
        "demands": "d",
        "failures": "cut",
        "forwarding": {"from": "fit"},
    }
    _seal(doc)
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "kept")
        before = n.ask(model, "fit")
        assert isinstance(recipe := request.forwarding, n.InstalledBefore)
        assert recipe.question == "fit"
        assert isinstance(table := recipe.table, n.BoundTable)
        assert table == before.forwarding
        assert table.offers == {
            "q": "1/1",
            "rows": (
                {"demand": "d", "expansion": 0, "sources": ({"node": "s", "units": 2},)},
                {"demand": "d", "expansion": 1, "sources": ({"node": "s", "units": 5},)},
            ),
        }
        assert len(table.keys) == 4
        (study,) = request.studies
        assert model.links.address(study.cases.links.targets_at(0)) == []
        assert model.links.address(study.cases.links.targets_at(1)) == ["sc"]


@pytest.mark.parametrize(
    ("sources", "rules", "at"),
    [
        ([], ("presence",), "sources"),
        ([{"node": "s", "units": 2}] * 2, ("stated-twice",), "node"),
        ([{"node": "b", "units": 2}, {"node": "s", "units": 1}], ("name-does-not-resolve",), "node"),
    ],
)
def test_bad_offers_name_the_field(
    tmp_path: Path, sources: list[dict[str, object]], rules: tuple[str, ...], at: str
) -> None:
    doc = _offer_rows()
    doc["results"]["installed"]["offers"]["rows"][1]["sources"] = sources
    _seal(doc)
    previous = None
    for model in _doors(doc, tmp_path):
        with pytest.raises(n.Refused) as refused:
            n.ask(model, "fit")
        diagnostics = tuple(
            (issue.rule, issue.message, tuple(p.key_path for p in issue.places))
            for issue in refused.value.refusals
        )
        assert tuple(issue[0] for issue in diagnostics) == rules
        assert all(path[-1] == at for _, _, paths in diagnostics for path in paths)
        assert previous is None or diagnostics == previous
        previous = diagnostics


def test_recorded_offer_is_sent_without_readmission(tmp_path: Path) -> None:
    doc = _diamond()
    doc["demands"]["d"]["rate"] = 30
    capture = doc["results"]["installed"]
    capture["case"] = {"down": ["bt"]}
    _seal(doc)
    for model in _doors(doc, tmp_path):
        assert _amounts(_answer(model).studies[0], 0, "offered", "admitted", "delivered") == [30, 0, 0]
    capture["offers"] = {
        "q": 1,
        "rows": [{"demand": "d", "expansion": 0, "sources": [{"node": "s", "units": 20}]}],
    }
    for model in _doors(doc, tmp_path):
        assert _amounts(_answer(model).studies[0], 0, "offered", "delivered", "lost_path") == [20, 10, 10]


def test_equal_rows_are_independent_of_order_and_provenance(tmp_path: Path) -> None:
    doc = _diamond()
    installed = doc["results"]["installed"]
    copy = deepcopy(installed)
    copy["forwarding"].reverse()
    copy["forwarding"][-1]["next_hops"].reverse()
    copy["model"]["producer"] = "another writer"
    doc["results"]["copy"] = copy
    doc["questions"]["copy"] = {"type": "placement", "demands": "d", "forwarding": {"table": "copy"}}
    _seal(doc)
    for model in _doors(doc, tmp_path):
        a, b = [n.ask(model, question).forwarding for question in ("fit", "copy")]
        assert isinstance(a, n.BoundTable) and isinstance(b, n.BoundTable)
        assert a.keys == b.keys
        assert a.producer is None and b.producer == "another writer"
    copy["forwarding"][-1]["next_hops"][0]["weight"] = 2
    for model in _doors(doc, tmp_path):
        a, b = [n.ask(model, question).forwarding for question in ("fit", "copy")]
        assert isinstance(a, n.BoundTable) and isinstance(b, n.BoundTable)
        assert a.keys != b.keys


def test_list_matches_directions_circuits_and_round_trips(tmp_path: Path) -> None:
    doc = _diamond()
    for node in "bs":
        doc["network"]["nodes"][node]["location"] = node.upper()
    doc["physical"] = {
        "S": {},
        "B": {},
        "p": {"ends": ["S", "B"]},
        "q": {"ends": ["S", "B"]},
    }
    doc["network"]["links"]["sb"]["via"] = {"p": 2, "q": 1}
    doc["network"]["links"]["sb"]["capacity"] = 12
    doc["failures"] = {"dir": {"links": "sb", "from": "s"}, "circuit": {"physical": "p"}}
    doc["questions"]["fit"].update(
        failures=["dir", "circuit"], forwarding={"table": ["dir", "installed", "circuit"]}
    )
    for name, case in (
        ("dir", {"down": [{"links": "sb", "from": "s"}]}),
        ("circuit", {"circuits": [{"link": "sb", "carriers": {"p": 2}}]}),
    ):
        doc["results"][name] = deepcopy(doc["results"]["installed"])
        doc["results"][name]["case"] = case
    _seal(doc)
    for model in _doors(doc, tmp_path):
        answer = _answer(model)
        circuit = next(study for study in answer.studies if study.name == "circuit")
        direction = next(study for study in answer.studies if study.name == "dir")
        assert circuit.table(1) == "circuit"
        assert direction.table(1) == "dir"
        assert _amounts(circuit, 1, "admitted", "delivered") == [8, 8]
        assert _amounts(direction, 1, "admitted", "delivered") == [0, 0]
        names = {
            (i, j): ("b" if study.name == "circuit" else "d") if j else ("a" if i == 0 else "c")
            for i, study in enumerate(answer.studies)
            for j in (0, 1)
        }
        records = n.forwarding_records(answer, names)
        actual = cast(dict[str, dict[str, n.RecordValue]], records["results"])
        assert actual["b"]["case"] == {"circuits": [{"link": "sb", "carriers": {"p": 2}}]}
        assert actual["d"]["case"] == {"down": [{"links": "sb", "from": "s"}]}
        # Exported separate snapshots bind to the same conditions with new record names.
        separate = tmp_path / "results.yaml"
        del actual["c"]
        separate.write_text(model_yaml(records))
        newer = deepcopy(doc)
        del newer["results"]
        newer["questions"]["fit"]["forwarding"] = {"table": ["a", "b", "d"]}
        after = n.build_model(newer)
        request = n.ask(after, "fit", results=n.read_results(separate))
        replayed = n.attach(after, request, netgraph_replay(request))
        assert {s.name: s.value("delivered", 1) for s in replayed.studies} == {
            "circuit": [8],
            "dir": [0],
        }


@pytest.mark.parametrize(
    ("kind", "rule", "text"),
    [
        ("ambiguous", "stated-twice", "Tables installed, copy match ~ case 0: healthy"),
        ("failure", "presence", "cut case 1: bt (b, t)"),
        ("drain", "presence", "case 0: healthy, hard drain of bt (b, t)"),
    ],
)
def test_list_refuses_a_missing_or_ambiguous_condition(
    tmp_path: Path, kind: str, rule: str, text: str
) -> None:
    doc = _diamond()
    fit = doc["questions"]["fit"]
    fit["forwarding"]["table"] = ["installed"]
    if kind == "ambiguous":
        doc["results"]["copy"] = deepcopy(doc["results"]["installed"])
        fit["forwarding"]["table"].append("copy")
    elif kind == "failure":
        doc["failures"] = {"cut": {"links": "bt"}}
        fit["failures"] = "cut"
    else:
        doc["maintenance"] = {"work": {"select": {"links": "bt"}, "phases": [{"drain": "hard"}]}}
        fit["maintenance"] = ["work"]
    _seal(doc)
    for model in _doors(doc, tmp_path):
        with pytest.raises(n.Refused, match=text.replace("(", r"\(").replace(")", r"\)")) as refused:
            n.ask(model, "fit")
        assert refused.value.refusals[0].rule == rule


_UNDECLARED = "results 'installed': undeclared field "


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("kind", "forwarding", _UNDECLARED + "'kind'"),
        ("answers", {"question": "fit"}, _UNDECLARED + "'answers'"),
        ("coverage", {}, _UNDECLARED + "'coverage'"),
        ("meetings", {}, _UNDECLARED + "'meetings'"),
        ("fingerprint", "sha256:" + "0" * 64, _UNDECLARED + "'fingerprint'"),
        ("forwarding", {"row": {}}, "Write forwarding as a list"),
        ("model.view", "detailed", _UNDECLARED + "'model.view'"),
        ("forwarding.reason", "hint", _UNDECLARED + "'forwarding.reason'"),
        ("forwarding.next_hops", "sb", "Write forwarding.next_hops as a list"),
        ("forwarding.next_hops", ["sb"], "Write each next hop as a link reference"),
        ("forwarding.next_hops", {"sb": 1}, "Write forwarding.next_hops as a list"),
        ("case", {"silent": ["sb"]}, _UNDECLARED + "'case.silent'"),
        ("case", {"hard_drain": ["sb"]}, _UNDECLARED + "'case.hard_drain'"),
        ("case", {"soft_drain": ["sb"]}, _UNDECLARED + "'case.soft_drain'"),
        ("case", {"failed": []}, _UNDECLARED + "'case.failed'"),
        ("case", {"forwarding_state": "converged"}, _UNDECLARED + "'case.forwarding_state'"),
        ("case", {"circuits": {"sb": {"p": 1}}}, "case.circuits as a list"),
    ],
)
def test_another_record_form_is_an_ordinary_refusal(
    tmp_path: Path, field: str, value: object, message: str
) -> None:
    doc = _diamond()
    _seal(doc)
    assert n.ask(n.build_model(doc), "fit").replays
    record = cast(dict[str, Any], doc["results"]["installed"])
    parent, dot, child = field.partition(".")
    if dot:
        target = record[parent][0] if parent == "forwarding" else record[parent]
        target[child] = value
    else:
        record[field] = value
    path = tmp_path / "bad.yaml"
    path.write_text(model_yaml(doc))
    responses: list[tuple[str, str, object]] = []
    for read in (lambda: n.build_model(doc), lambda: n.read_model(path)):
        with pytest.raises(n.Refused) as refused:
            read()
        (issue,) = refused.value.refusals
        assert message in issue.message
        responses.append((issue.rule, issue.message, issue.places[0].key_path))
    assert responses[0] == responses[1]


def test_weighted_concrete_wires_and_wide_weights(tmp_path: Path) -> None:
    doc = _diamond()
    doc["network"]["nodes"] = {"s": {}, "t": {"count": 8}}
    doc["network"]["links"] = {"fan": {"ends": ["s", "t"], "capacity": 10}}
    doc["demands"]["d"].update(destination="t[1]", rate=9)
    doc["domains"]["net"]["forwarding"]["admission"] = "none"
    rows = cast(list[dict[str, Any]], doc["results"]["installed"]["forwarding"])
    rows[:] = [
        {
            "node": "s",
            "domain": "net",
            "destination": "t[1]",
            "next_hops": [
                {"link": "fan", "from": "s", "to": f"t[{i}]", "weight": 2**63 - 1}
                for i in reversed(range(1, 9))
            ],
        },
        {"node": "t[1]", "domain": "net", "destination": "t[1]", "action": "receive"},
        {"node": "t[2..8]", "domain": "net", "destination": "t[1]", "action": "drop"},
    ]
    _seal(doc)
    for model in _doors(doc, tmp_path):
        study = _answer(model).studies[0]
        loads = study.loaded(0)
        assert [(model.links.identity(wire), amount) for wire, _, amount, _ in loads] == [
            (f"fan (s, t[{i}])", 2 if i == 1 else 1) for i in range(1, 9)
        ]
        assert _amounts(study, 0, "delivered", "lost_path") == [2, 7]
    rows[0]["next_hops"] = {"fan": 1}
    with pytest.raises(n.Refused, match="Write forwarding.next_hops as a list"):
        n.build_model(doc)


def test_second_failure_keeps_the_capture_injection(tmp_path: Path) -> None:
    doc = _diamond()
    doc["results"]["installed"]["case"] = {"down": ["bt"]}
    hops = doc["results"]["installed"]["forwarding"][0]["next_hops"]
    hops[:] = [{"link": "sc"}]
    doc["network"]["links"]["ct"]["capacity"] = 4
    doc["failures"] = {"second": {"links": "ct"}}
    doc["questions"]["fit"]["failures"] = ["second"]
    _seal(doc)
    for model in _doors(doc, tmp_path):
        study = _answer(model).studies[0]
        assert _amounts(study, 0, "admitted", "delivered", "unadmitted") == [4, 4, 6]
        assert _amounts(study, 1, "admitted", "delivered", "lost_path") == [4, 0, 4]
        assert _loads(model, study, 1)["sc", "s"] == 4


@pytest.mark.parametrize("door", [0, 1], ids=["builder", "file"])
def test_admission_uses_the_capture_instead_of_the_first_target(tmp_path: Path, door: int) -> None:
    doc = _diamond()
    doc["results"]["installed"]["case"] = {"down": ["ct"]}
    doc["failures"] = {"later": {"links": "sb", "effect": "drop"}}
    doc["questions"]["fit"]["failures"] = ["later"]
    _seal(doc)
    model = _doors(doc, tmp_path)[door]
    study = _answer(model).studies[0]
    # In the capture, the first unit reaches t via b. A second would go via c and fail at ct.
    # The healthy target could admit all ten, but it receives only the capture's one unit.
    assert _amounts(study, 0, "offered", "admitted", "delivered") == [10, 1, 1]
    assert _amounts(study, 1, "offered", "admitted", "delivered", "lost_path") == [10, 1, 0, 1]


def test_hop_with_to_and_no_from_refuses_at_to(tmp_path: Path) -> None:
    doc = _diamond()
    hops = doc["results"]["installed"]["forwarding"][0]["next_hops"]
    hops[0]["to"] = "b"
    _seal(doc)
    for model in _doors(doc, tmp_path):
        with pytest.raises(n.Refused) as refused:
            n.ask(model, "fit")
        (issue,) = refused.value.refusals
        assert issue.rule == "presence"
        assert issue.message == "Write from with to: {link: sb, from: <node>, to: b}"
        assert tuple(p.key_path for p in issue.places) == (
            ("results", "installed", "forwarding", n.Index(0), "next_hops", n.Index(0), "to"),
        )


def test_controlled_rows_of_one_priority_are_admitted_in_whole_turns(tmp_path: Path) -> None:
    doc = _offer_rows()
    del doc["results"]["installed"]["offers"]
    doc["network"]["links"]["sb"]["capacity"] = 9
    doc["demands"] = {name: {"source": "s", "destination": "b", "rate": 10} for name in ("b", "a")}
    doc["questions"]["fit"]["demands"] = ["b", "a"]
    doc["questions"]["fresh"]["demands"] = ["b", "a"]
    _seal(doc)
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        fresh = n.ask(model, "fresh")
        assert model.demands.address(fresh.demands.rows) == ["a", "b"]
        assert fresh.pairs.expansion == (0, 0)
        assert fresh.pairs.units().tolist() == [10, 10]
        assert fresh.network.capacity.from_a.value_at(int(model.links.rows(("sb",))[0])) == 9
        # sb's nine units go in turns from the first address: a, b, a, b, a, b, a, b, a.
        (study,) = n.attach(model, request, netgraph_replay(request)).studies
        assert study.leaf_value("admitted", 0) == study.leaf_value("delivered", 0) == [5, 4]
        assert study.leaf_value("unadmitted", 0) == [5, 6]
    doc["network"]["links"]["sb"]["capacity"] = 20
    _seal(doc)
    for model in _doors(doc, tmp_path):
        assert _answer(model).studies[0].value("delivered", 0) == [10, 10]


def test_capture_quantum_and_omitted_local_reaction(tmp_path: Path) -> None:
    doc = _offer_rows()
    table = doc["results"]["installed"]
    doc["units"]["resolution"] = 0.5
    table["offers"]["q"] = "1/2"
    _seal(doc)
    for model in _doors(doc, tmp_path):
        assert _answer(model).studies[0].leaf_value("delivered", 0) == [1, Fraction(5, 2)]
        req = n.ask(model, "fit")
        with pytest.raises(n.Refused, match="replay quantum 1") as refused:
            netgraph_replay(req, 1)
        assert refused.value.refusals[0].places[0].key_path[-1] == "q"


def test_a_capture_on_a_failure_needs_the_written_local_reaction(tmp_path: Path) -> None:
    doc = _diamond()
    del doc["network"]["nodes"]["s"]["local_repair"]
    doc["failures"] = {"cut": {"links": "sb"}}
    doc["questions"]["fit"]["failures"] = ["cut"]
    _seal(doc)
    for model in _doors(doc, tmp_path):
        with pytest.raises(n.Refused, match="Write local_repair on s") as refused:
            n.ask(model, "fit")
        assert refused.value.refusals[0].rule == "missing-fact"


def test_multiwire_circuit_capture_names_a_concrete_wire(tmp_path: Path) -> None:
    doc = _offer_rows()
    doc["network"] = {
        "nodes": {"s": {"location": "S"}, "b": {"location": "T"}, "c": {"location": "T"}},
        "links": {"fan": {"ends": ["s", ["b", "c"]], "capacity": 10, "via": {"p": 1, "q": 1}}},
    }
    doc["physical"] = {
        "S": {},
        "T": {},
        "p": {"ends": ["S", "T"]},
        "q": {"ends": ["S", "T"]},
    }
    table = doc["results"]["installed"]
    for row in table["forwarding"]:
        if "next_hops" in row:
            row["next_hops"] = [{"link": "fan", "from": "s", "to": row["destination"]}]
    capture = {"circuits": [{"link": {"link": "fan", "from": "s", "to": "c"}, "carriers": {"q": 1}}]}
    table["case"] = capture
    table["offers"]["rows"][0]["sources"][0]["units"] = 8
    doc["questions"]["fit"].update(max_loss=2, max_utilization=0.75)
    _seal(doc)
    for model in _doors(doc, tmp_path):
        answer = _answer(model)
        study = answer.studies[0]
        assert study.leaf_value("offered", 0) == [2, 8]
        assert study.leaf_value("delivered", 0) == [2, 5]
        assert study.leaf_value("lost_capacity", 0) == [0, 3]
        (wire,) = map(int, model.links.link_rows([("fan", "s", "c")]))
        (sender,) = map(int, model.nodes.rows(["s"]))
        assert answer.verdict == "violated"
        assert answer.violating == (
            n.Violation((), None, 0, "max_loss", None, None, 3, 2, context=study.context(0)),
            n.Violation(
                (),
                None,
                0,
                "max_utilization",
                None,
                (wire, sender),
                1,
                Fraction(3, 4),
                context=study.context(0),
            ),
        )
        records = n.forwarding_records(answer, {(0, 0): "round-trip"})
        built = n.build_results(records)
        separate = tmp_path / "results.yaml"
        separate.write_text(model_yaml(records))
        request_doc = deepcopy(doc)
        del request_doc["results"]
        request_doc["questions"]["fit"]["forwarding"]["table"] = "round-trip"
        request_model = n.build_model(request_doc)
        r1 = n.ask(request_model, "fit", results=built)
        r2 = n.ask(request_model, "fit", results=n.read_results(separate))
        assert r1 == r2
        output = n.attach(request_model, r2, netgraph_replay(r2))
        assert output.studies[0].leaf_value("delivered", 0) == [2, 5]
        assert output.verdict == answer.verdict
        assert output.view_digest == answer.view_digest
        assert output.document_digest != answer.document_digest
        assert output.violating == tuple(
            replace(v, context=output.studies[0].context(0)) for v in answer.violating
        )


def test_named_table_list_ignores_drops_but_not_plan_drains(tmp_path: Path) -> None:
    doc = _diamond()
    doc["maintenance"] = {"work": {"select": {"links": "bt", "from": "b"}, "phases": [{"drain": "hard"}]}}
    doc["failures"] = {"invisible": {"links": "sb", "effect": "drop"}}
    doc["questions"]["fit"].update(
        failures=["invisible"], maintenance=["work"], forwarding={"table": ["drained", "installed"]}
    )
    table = deepcopy(doc["results"]["installed"])
    table["case"] = {"drain": {"hard": [{"links": "bt", "from": "b"}]}}
    doc["results"]["drained"] = table
    _seal(doc)
    for model in _doors(doc, tmp_path):
        base, drained = _answer(model).studies
        assert [base.table(0), base.table(1), drained.table(0), drained.table(1)] == [
            "installed",
            "installed",
            "drained",
            "drained",
        ]
        for study, offered, admitted, delivered in ((base, 10, 10, 5), (drained, 10, 0, 0)):
            assert _amounts(study, 1, "offered", "admitted", "delivered") == [offered, admitted, delivered]
