"""Exclusions in request rows and in recorded forwarding."""

from itertools import permutations
from pathlib import Path
from typing import Any

import pytest
import yaml
from _composition_inputs import compose_records
from _netgraph import netgraph_replay

import netlab_model as n

_NamedTargets = tuple[list[str], list[str], list[tuple[str, str]]]


def _triangle() -> dict[str, Any]:
    return {
        "units": {"resolution": 1},
        "network": {
            "nodes": {"A": {}, "B": {}, "C": {}},
            "links": {
                "L": {"ends": ["A", "C"], "capacity": 10},
                "ab": {"ends": ["A", "B"], "capacity": 10},
                "bc": {"ends": ["B", "C"], "capacity": 10},
            },
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "A", "destination": "C", "rate": 8}},
        "questions": {"fit": {"type": "placement", "demands": "**"}},
    }


def _named(model: n.Model, targets: n.ActionTargets) -> _NamedTargets:
    return (
        model.nodes.address(targets.nodes),
        model.links.address(targets.links),
        [(model.links.address([link])[0], model.nodes.addresses[sender]) for link, sender in targets.edges],
    )


def _demands(request: n.Request) -> dict[str, _NamedTargets]:
    model = request.model
    names = model.demands.address(request.demands.rows)
    return dict(zip(names, (_named(model, value) for value in request.demands.exclude), strict=True))


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_set_and_rule_contributions_resolve_after_all_rules(order: tuple[int, ...]) -> None:
    doc = _triangle()
    demand = doc["demands"]["d"]
    doc["demands"] = {
        "bulk": {
            "exclude": "B",
            "demands": {
                "nightly": {
                    "exclude": {"links": "L", "from": "A"},
                    "demands": {"replication": demand},
                }
            },
        },
        "backup": {**demand, "rate": 2},
    }
    rules = [
        {"demands": "bulk/nightly/replication", "set": {"exclude": {"links": "L", "from": "C"}}},
        {"demands": "backup", "set": {"exclude": {"links": "**", "match": {"attrs.leased": True}}}},
        {"links": "L", "set": {"attrs.leased": True}},
    ]
    doc["rules"] = [rules[i] for i in order]
    request = n.ask(n.build_model(doc), "fit")
    assert _demands(request) == {
        "bulk/nightly/replication": (["B"], ["L"], []),
        "backup": ([], ["L"], []),
    }


def test_demand_rule_on_set_and_direct_contributions_round_trip(tmp_path: Path) -> None:
    doc = _triangle()
    demand = doc["demands"]["d"]
    demand["exclude"] = ["B", {"links": "L", "from": "A"}]
    doc["demands"] = {"bulk": {"exclude": "ab", "demands": {"d": demand}}}
    doc["rules"] = [
        {"demands": "bulk", "set": {"exclude": "L"}},
        {"demands": "bulk/d", "set": {"exclude": {"links": "ab", "from": "A"}}},
        {"demands": "bulk/d", "set": {"exclude": {"links": "bc", "from": "C"}}},
    ]
    doc["questions"]["scale"] = {"type": "max_scale", "demands": "bulk", "resolution": 1}
    model = n.build_model(doc)
    path = tmp_path / "model.netlab"
    n.save_model(model, path)
    source = tmp_path / "model.yaml"
    source.write_text(n.write_model(model))
    for loaded in (model, n.load_model(path), n.read_model(source)):
        for question in ("fit", "scale"):
            assert _demands(n.ask(loaded, question)) == {"bulk/d": (["B"], ["L", "ab"], [("bc", "C")])}


def test_bound_exclusion_on_each_member_can_be_extended_by_a_rule() -> None:
    doc = _triangle()
    demand = doc["demands"]["d"]
    demand["expand"] = {"vars": [{"wire": ["L", "ab"]}]}
    demand["exclude"] = {"links": "$wire", "from": "A"}
    doc["rules"] = [{"demands": "d", "set": {"exclude": "bc"}}]
    request = n.ask(n.build_model(doc), "fit")
    assert _demands(request) == {
        "d[L]": ([], ["bc"], [("L", "A")]),
        "d[ab]": ([], ["bc"], [("ab", "A")]),
    }


def test_max_flow_exclude_is_one_column_for_all_pairs_and_cases() -> None:
    doc = _triangle()
    doc["failures"] = {"cut": {"links": "ab"}}
    doc["questions"]["flow"] = {
        "type": "max_flow",
        "source": ["A", "B"],
        "destination": "C",
        "mode": "pairwise",
        "failures": "cut",
        "exclude": {"links": "L", "from": "A", "to": "C"},
    }
    request = n.ask(n.build_model(doc), "flow")
    assert request.flows is not None
    assert _named(request.model, request.flows.exclude) == ([], [], [("L", "A")])
    assert request.demands.exclude == ()
    assert len(request.studies[0].cases.causes) == 2
    del doc["questions"]["flow"]["exclude"]
    flows = n.ask(n.build_model(doc), "flow").flows
    assert flows is not None and flows.exclude == n.ActionTargets()


def test_rules_on_two_max_flow_questions_keep_their_placed_items() -> None:
    doc = _triangle()
    flow = {"type": "max_flow", "source": "A", "destination": "C"}
    doc["questions"] = {
        "f": flow.copy(),
        "g": flow.copy(),
        "bound": {**flow, "expand": {"vars": [{"wire": ["L", "ab"]}]}, "exclude": "$wire"},
    }
    doc["rules"] = [
        {"questions": "f", "set": {"exclude": "L"}},
        {"questions": "g", "set": {"exclude": {"links": "L", "from": "A"}}},
    ]
    model = n.build_model(doc)
    expected: dict[str, _NamedTargets] = {
        "f": ([], ["L"], []),
        "g": ([], [], [("L", "A")]),
        "bound[L]": ([], ["L"], []),
        "bound[ab]": ([], ["ab"], []),
    }
    for question, wanted in expected.items():
        bound = n.ask(model, question).flows
        assert bound is not None and _named(model, bound.exclude) == wanted


@pytest.mark.parametrize("record", ["demand", "set", "question"])
@pytest.mark.parametrize(
    ("written", "link", "equivalents"),
    [
        ("/L", "L", ("L", ["L"], ["/L"])),
        ("x[02]", "x[2]", ("x[2]", ["x[2]"], ["/x[02]"])),
        ("L", "L", ("/L", ["L"], ["/L"])),
        ({"links": "L"}, "L", ({"links": "/L"}, [{"links": "L"}])),
    ],
)
def test_unlisted_exclusion_round_trips_as_written(
    tmp_path: Path, record: str, written: str | dict[str, str], link: str, equivalents: tuple[object, ...]
) -> None:
    doc = _triangle()
    doc["network"]["links"]["x"] = {"ends": ["A", "C"], "capacity": 10, "count": 2}
    demand = doc["demands"]["d"]
    question = "fit"
    where: dict[str, Any]
    if record == "set":
        where = {"demands": {"d": demand}}
        doc["demands"] = {"bulk": where}
        key = ("demands", "bulk")
    elif record == "question":
        question = "flow"
        where = {"type": "max_flow", "source": "A", "destination": "C"}
        doc["questions"][question] = where
        key = ("questions", "flow")
    else:
        where = demand
        key = ("demands", "d")
    where["exclude"] = written
    source = tmp_path / "source.yaml"
    source.write_text(yaml.safe_dump(doc))
    model = n.read_model(source)
    request = n.ask(model, question)
    targets = request.flows.exclude if request.flows is not None else request.demands.exclude[0]
    assert _named(model, targets) == ([], [link], [])
    output = tmp_path / "written.yaml"
    output.write_text(n.write_model(model))
    assert n.read_document(output.read_bytes(), name=str(output)).part(*key, "exclude").data() == written
    saved = tmp_path / "model.netlab"
    n.save_model(model, saved)
    loaded = n.load_model(saved)
    assert n.ask(loaded, question) == request
    assert loaded == n.read_model(output) == model
    for equivalent in equivalents:
        where["exclude"] = equivalent
        assert model == n.build_model(doc)


def _parameter_triangle() -> dict[str, Any]:
    doc = _triangle()
    doc["network"]["links"]["w"] = {"ends": ["A", "C"], "capacity": 10, "count": 2}
    doc["blueprints"] = {"Bulk": {"params": {"exclude": "bc"}}}
    doc["demands"]["d"]["blueprint"] = "Bulk"
    return doc


def _assert_exclusions_read_back_equal(model: n.Model, path: Path, expected: list[str]) -> None:
    request = n.ask(model, "fit")
    assert _demands(request) == {"d": ([], expected, [])}
    path.write_text(n.write_model(model))
    reread = n.read_model(path)
    assert _demands(n.ask(reread, "fit")) == _demands(request)
    assert reread == model


@pytest.mark.parametrize("record", ["instance", "default", "demand"])
@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("L", "ab", ["L", "ab"]),
        ("/L", "/ab", ["L", "ab"]),
        ("/L", "ab", ["L", "ab"]),
        ("L", "/ab", ["L", "ab"]),
        ("/L", "L", ["L"]),
        ("L", "/L", ["L"]),
        ("w[01]", "ab", ["ab", "w[1]"]),
        (["/L"], ["/ab"], ["L", "ab"]),
        ({"links": "/L"}, {"links": "/ab"}, ["L", "ab"]),
    ],
)
def test_exclusion_union_of_two_documents_reads_back_equal(
    tmp_path: Path, record: str, left: object, right: object, expected: list[str]
) -> None:
    doc = _parameter_triangle()
    if record == "instance":
        doc["demands"]["d"]["params"] = {"exclude": left}
        overlay = {"demands": {"d": {"params": {"exclude": right}}}}
    elif record == "default":
        doc["blueprints"]["Bulk"]["params"]["exclude"] = left
        overlay = {"blueprints": {"Bulk": {"params": {"exclude": right}}}}
    else:
        del doc["blueprints"], doc["demands"]["d"]["blueprint"]
        doc["demands"]["d"]["exclude"] = left
        overlay = {"demands": {"d": {"exclude": right}}}
    _assert_exclusions_read_back_equal(compose_records(doc, overlay), tmp_path / "written.yaml", expected)


@pytest.mark.parametrize(
    ("written", "expected"), [("/L", ["L"]), (["/L", "/ab"], ["L", "ab"]), (["L", "ab"], ["L", "ab"])]
)
def test_exclusion_parameter_in_one_document_reads_back_equal(
    tmp_path: Path, written: str | list[str], expected: list[str]
) -> None:
    doc = _parameter_triangle()
    params = {"exclude": written}
    doc["demands"]["d"]["params"] = params
    model = n.build_model(doc)
    _assert_exclusions_read_back_equal(model, tmp_path / "written.yaml", expected)
    if isinstance(written, str):
        for spelling in ("L", ["L"], ["/L"]):
            params["exclude"] = spelling
            assert model == n.build_model(doc)


def test_exclusion_on_blueprint_unites_two_documents(tmp_path: Path) -> None:
    doc = _triangle()
    doc["blueprints"] = {"Bulk": {"exclude": "/L"}}
    doc["demands"]["d"]["blueprint"] = "Bulk"
    model = compose_records(doc, {"blueprints": {"Bulk": {"exclude": "ab"}}})
    _assert_exclusions_read_back_equal(model, tmp_path / "written.yaml", ["L", "ab"])


def test_max_flow_unites_written_and_rule_contributions() -> None:
    doc = _triangle()
    doc["questions"]["flow"] = {"type": "max_flow", "source": "A", "destination": "C", "exclude": "L"}
    doc["rules"] = [
        {"questions": "flow", "set": {"exclude": {"links": "ab", "from": "B"}}},
        {"questions": "flow", "set": {"exclude": {"links": "bc", "from": "C"}}},
    ]
    model = compose_records(doc, {"questions": {"flow": {"exclude": {"links": "ab", "from": "A"}}}})
    request = n.ask(model, "flow")
    assert request.flows is not None
    assert _named(model, request.flows.exclude) == ([], ["L", "ab"], [("bc", "C")])


@pytest.mark.parametrize(
    ("item", "rule"),
    [
        ({"physical": "p"}, "unknown-key"),
        ({"domains": "net"}, "unknown-key"),
        ({"links": "L", "to": "C"}, "unknown-key"),
        ({"links": "**", "match": {"attrs.leased": True}, "from": "A"}, "unknown-key"),
        ({"nodes": "B", "links": "L"}, "selection-kind"),
        ({"links": "L", "from": "B"}, "not-its-end"),
        ({"links": "**", "match": {"attrs.leased": True}}, "selection-finds-nothing"),
        ("absent", "name-does-not-resolve"),
        ("L", "names-two"),
    ],
)
def test_invalid_capture_item_forms_have_the_same_refusal_in_exclude(item: object, rule: str) -> None:
    doc = _triangle()
    doc["physical"] = {"p": {}}
    doc["network"]["nodes"]["L"] = {}
    doc["demands"]["d"]["exclude"] = item
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), "fit")
    (issue,) = error.value.refusals
    assert issue.rule == rule
    assert issue.places[0].key_path[:3] == ("demands", "d", "exclude")


def test_holder_and_nested_selection_item_forms() -> None:
    doc = _triangle()
    doc["network"]["nodes"].update({"spares": {"nodes": {"x": {}, "y": {}}}})
    doc["network"]["links"]["h"] = {"ends": ["A", "C"], "links": {"one": {"capacity": 5}}}
    doc["network"]["links"]["L"]["attrs.leased"] = True
    doc["demands"]["d"]["exclude"] = [
        "spares",
        "h",
        {"links": {"links": "**", "match": {"attrs.leased": True}}, "from": "A"},
        {"links": "ab", "ends": ["A", "B"]},
    ]
    assert _demands(n.ask(n.build_model(doc), "fit")) == {
        "d": (["spares/x", "spares/y"], ["ab", "h/one"], [("L", "A")])
    }


def _ask_with_exclusion(doc: dict[str, Any], kind: str, exclude: object) -> n.Request:
    if kind == "placement":
        doc["demands"]["d"]["exclude"] = exclude
        return n.ask(n.build_model(doc), "fit")
    doc["questions"]["flow"] = {
        "type": "max_flow",
        "source": "A",
        "destination": "C",
        "exclude": exclude,
    }
    return n.ask(n.build_model(doc), "flow")


@pytest.mark.parametrize("kind", ["placement", "max_flow"])
@pytest.mark.parametrize(
    ("count", "exclude", "links", "edges"),
    [
        pytest.param(0, "trunk", [], [], id="empty"),
        pytest.param(0, ["trunk", "L"], ["L"], [], id="mixed"),
        pytest.param(0, {"links": "*"}, ["L", "ab", "bc"], [], id="pattern"),
        pytest.param(1, "trunk", ["trunk/wire[1]"], [], id="live"),
        pytest.param(0, {"links": "trunk", "from": "A"}, [], [], id="empty-direction"),
        pytest.param(1, {"links": "trunk", "from": "A"}, [], [("trunk/wire[1]", "A")], id="live-direction"),
    ],
)
def test_link_holder_excludes_only_its_forwarding_wires(
    kind: str, count: int, exclude: object, links: list[str], edges: list[tuple[str, str]]
) -> None:
    doc = _triangle()
    doc["network"]["links"]["trunk"] = {
        "ends": ["A", "C"],
        "links": {"wire": {"ends": ["A", "C"], "capacity": 5, "count": count}},
    }
    request = _ask_with_exclusion(doc, kind, exclude)
    if kind == "max_flow":
        assert request.flows is not None
        targets = request.flows.exclude
    else:
        (targets,) = request.demands.exclude
    assert _named(request.model, targets) == ([], links, edges)
    assert request.model.links.address(request.network.link_rows) == (
        ["L", "ab", "bc"] if count == 0 else ["L", "ab", "bc", "trunk/wire[1]"]
    )


@pytest.mark.parametrize("kind", ["placement", "max_flow"])
def test_plain_count_zero_link_name_is_still_refused(kind: str) -> None:
    doc = _triangle()
    doc["network"]["links"]["spare"] = {"ends": ["A", "C"], "capacity": 5, "count": 0}
    with pytest.raises(n.Refused) as error:
        _ask_with_exclusion(doc, kind, "spare")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message, issue.places[0].key_path) == (
        "name-does-not-resolve",
        "'spare' names no node or link. Write a node or link address",
        ("questions", "flow", "exclude") if kind == "max_flow" else ("demands", "d", "exclude"),
    )
    doc["network"]["links"]["spare"]["count"] = 1
    request = _ask_with_exclusion(doc, kind, "spare")
    targets = request.flows.exclude if request.flows is not None else request.demands.exclude[0]
    assert _named(request.model, targets) == ([], ["spare[1]"], [])


def test_excluded_own_end_at_zero_rate_reports_all_contributing_places(tmp_path: Path) -> None:
    doc = _triangle()
    doc["demands"] = {
        "bulk": {
            "exclude": "A",
            "demands": {"d": {"source": ["A", "B"], "destination": "C", "mode": "combine", "rate": 0}},
        }
    }
    doc["rules"] = [
        {"demands": "bulk/d", "set": {"exclude": "A"}},
        {"demands": "bulk/d", "set": {"exclude": "L"}},
    ]
    doc["failures"] = {"cut": {"nodes": "A"}}
    doc["questions"]["fit"]["failures"] = "cut"
    model = n.build_model(doc)
    path = tmp_path / "model.netlab"
    n.save_model(model, path)
    for loaded in (model, n.load_model(path)):
        with pytest.raises(n.Refused) as error:
            n.ask(loaded, "fit")
        (issue,) = error.value.refusals
        assert (issue.rule, issue.elements) == ("rule-refused", ("bulk/d", "A"))
        assert {place.key_path for place in issue.places} == {
            ("demands", "bulk", "exclude"),
            ("rules", n.Index(0), "set", "exclude"),
        }


def test_only_max_flow_ends_that_appear_in_a_pair_are_checked() -> None:
    doc = _triangle()
    doc["network"]["nodes"] = {
        "A": {"attrs.site": "one"},
        "B": {"attrs.site": "two"},
        "C": {"attrs.site": "one"},
    }
    flow = {
        "type": "max_flow",
        "source": {"nodes": ["A", "B"], "group_by": "attrs.site"},
        "destination": {"nodes": "C", "group_by": "attrs.site"},
        "mode": "combine",
        "group_mode": "per_group",
        "exclude": "B",
    }
    doc["questions"]["flow"] = flow
    model = n.build_model(doc)
    request = n.ask(model, "flow")
    assert request.flows is not None and request.flows.pairs is not None
    assert [(model.nodes.address(s), model.nodes.address(t)) for s, t in request.flows.pairs] == [
        (["A"], ["C"])
    ]
    assert _named(model, request.flows.exclude) == (["B"], [], [])
    for end in ("A", "C"):
        flow["exclude"] = end
        with pytest.raises(n.Refused) as error:
            n.ask(n.build_model(doc), "flow")
        (issue,) = error.value.refusals
        assert (issue.rule, issue.elements, issue.places[0].key_path) == (
            "rule-refused",
            ("flow", end),
            ("questions", "flow", "exclude"),
        )


def test_excluded_destination_leaf_is_refused() -> None:
    doc = _triangle()
    doc["demands"]["d"]["exclude"] = "C"
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), "fit")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("rule-refused", ("d", "C"))


@pytest.mark.parametrize("mode", ["combine", "pairwise"])
@pytest.mark.parametrize(("side", "end"), [("source", "B"), ("destination", "C")])
def test_excluded_second_member_of_a_multi_leaf_end_is_refused(mode: str, side: str, end: str) -> None:
    doc = _triangle()
    demand = doc["demands"]["d"]
    demand["mode"] = mode
    demand[side] = ["A", "B"] if side == "source" else ["B", "C"]
    demand["exclude"] = end
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), "fit")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements, issue.places[0].key_path) == (
        "rule-refused",
        ("d", end),
        ("demands", "d", "exclude"),
    )


@pytest.mark.parametrize("end", ["A", "C"])
def test_excluded_ungrouped_max_flow_end_is_refused(end: str) -> None:
    doc = _triangle()
    doc["questions"]["flow"] = {"type": "max_flow", "source": "A", "destination": "C", "exclude": end}
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), "flow")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements, issue.places[0].key_path) == (
        "rule-refused",
        ("flow", end),
        ("questions", "flow", "exclude"),
    )


def _recorded(doc: dict[str, Any], rows: list[dict[str, Any]], **capture: object) -> n.Model:
    digest = n.view_digest(n.build_model(doc))
    doc["results"] = {"inst": {"model": {"digest": digest}, "forwarding": rows, **capture}}
    return n.build_model(doc)


def _row(node: str, domain: str = "net", **action: object) -> dict[str, Any]:
    return {"node": node, "domain": domain, "destination": "C", **action}


def _detour() -> list[dict[str, Any]]:
    return [
        _row("A", next_hops=[{"link": "ab"}]),
        _row("B", next_hops=[{"link": "bc"}]),
        _row("C", action="receive"),
    ]


@pytest.mark.parametrize(
    ("wrap", "item"),
    [((), "B"), ((), "L"), (("hard",), "B"), (("soft",), "L")],
)
def test_recorded_case_items_compare_equal_with_or_without_root_slash(
    wrap: tuple[str, ...], item: str
) -> None:
    def captured(spelling: str) -> n.Model:
        case = {"drain": {wrap[0]: [spelling]}} if wrap else {"down": [spelling]}
        return _recorded(_triangle(), _detour(), case=case)

    assert captured(item) == captured(f"/{item}")


@pytest.mark.parametrize("barred", [{"links": "ab", "from": "A"}, "ab", "B"])
def test_positive_hop_is_checked_even_if_down_in_capture_and_target(barred: object) -> None:
    doc = _triangle()
    doc["demands"]["d"]["exclude"] = barred
    doc["questions"]["fit"]["forwarding"] = {"table": "inst"}
    model = _recorded(doc, _detour(), case={"down": ["ab"]})
    with pytest.raises(n.Refused) as error:
        n.ask(model, "fit")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("rule-refused", ("inst", "d", "ab (A, B)", "A"))
    assert issue.places[0].key_path == ("results", "inst", "forwarding", n.Index(0))


@pytest.mark.parametrize("route", ["zero", "unreachable", "reverse"])
def test_only_positive_reachable_hops_in_the_excluded_direction_are_refused(route: str) -> None:
    doc = _triangle()
    doc["questions"]["fit"]["forwarding"] = {"table": "inst"}
    first, second, last = _detour()
    if route == "zero":
        doc["demands"]["d"]["exclude"] = "L"
        first["next_hops"].append({"link": "L", "weight": 0})
    elif route == "unreachable":
        doc["demands"]["d"]["exclude"] = "bc"
        first["next_hops"] = [{"link": "L"}]
    else:
        doc["demands"]["d"]["exclude"] = {"links": "ab", "from": "B"}
    model = _recorded(doc, [first, second, last])
    request = n.ask(model, "fit")
    assert n.attach(model, request, netgraph_replay(request)).studies[0].value("delivered", 0) == [8]


def test_reachable_handoff_changes_domain_on_the_same_device() -> None:
    doc = _triangle()
    doc["demands"]["d"]["exclude"] = {"links": "bc", "from": "B"}
    doc["domains"] = {
        "left": {"nodes": ["A", "B"], "links": "ab", "forwarding": {"routing": "shortest_paths"}},
        "right": {"nodes": ["B", "C"], "links": "bc", "forwarding": {"routing": "shortest_paths"}},
    }
    doc["questions"]["fit"]["forwarding"] = {"table": "inst"}
    rows = [
        _row("A", "left", next_hops=[{"link": "ab"}]),
        _row("B", "left", hand_to="right"),
        _row("B", "right", next_hops=[{"link": "bc"}]),
        _row("C", "right", action="receive"),
    ]
    model = _recorded(doc, rows)
    with pytest.raises(n.Refused) as error:
        n.ask(model, "fit")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("rule-refused", ("inst", "d", "bc (B, C)", "B"))
    assert issue.places[0].key_path == ("results", "inst", "forwarding", n.Index(2))


def test_restricted_classes_get_separate_verdicts_at_the_same_root() -> None:
    doc = _triangle()
    demand = doc["demands"]["d"]
    doc["demands"] = {"safe": {**demand, "exclude": "L"}, "unsafe": {**demand, "exclude": "ab"}}
    doc["questions"]["fit"]["forwarding"] = {"table": "inst"}
    model = _recorded(doc, _detour())
    with pytest.raises(n.Refused) as error:
        n.ask(model, "fit")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("rule-refused", ("inst", "unsafe", "ab (A, B)", "A"))


def _under_wcmp(doc: dict[str, Any]) -> None:
    doc["domains"]["net"]["forwarding"] = {
        "routing": "wcmp_controller",
        "igp_domain": {"nodes": ["A", "B"]},
        "bgp_edge": {"nodes": "C"},
    }


@pytest.mark.parametrize("question_type", ["placement", "max_scale"])
def test_unrestricted_wcmp_demand_is_accepted_beside_restricted_shortest_paths(question_type: str) -> None:
    doc = _triangle()
    doc["network"]["nodes"].update({"S": {}, "T": {}})
    doc["network"]["links"]["st"] = {"ends": ["S", "T"], "capacity": 10}
    doc["domains"]["net"]["nodes"] = ["A", "B", "C"]
    doc["domains"]["controller"] = {
        "nodes": ["S", "T"],
        "forwarding": {
            "routing": "wcmp_controller",
            "igp_domain": {"nodes": "S"},
            "bgp_edge": {"nodes": "T"},
        },
    }
    doc["demands"]["d"]["exclude"] = "L"
    doc["demands"]["ordinary"] = {"source": "S", "destination": "T", "rate": 2}
    doc["questions"]["fit"]["type"] = question_type
    if question_type == "max_scale":
        doc["questions"]["fit"]["resolution"] = 1
    request = n.ask(n.build_model(doc), "fit")
    assert _demands(request) == {"d": ([], ["L"], []), "ordinary": ([], [], [])}
    policies = dict(
        zip(request.model.demands.address(request.demands.rows), request.demands.forwarding, strict=True)
    )
    assert request.forwarding_models[policies["d"]].routing == "shortest_paths"
    assert request.forwarding_models[policies["ordinary"]].wcmp_controller is not None


@pytest.mark.parametrize("question", ["fit", "replay", "scale"])
def test_exclude_with_computed_wcmp_is_refused(question: str) -> None:
    doc = _triangle()
    _under_wcmp(doc)
    doc["questions"]["replay"] = {"type": "placement", "demands": "**", "forwarding": {"from": "fit"}}
    doc["questions"]["scale"] = {"type": "max_scale", "demands": "**", "resolution": 1}
    request = n.ask(n.build_model(doc), question)
    assert request.forwarding_models[0].wcmp_controller is not None
    doc["demands"]["d"]["exclude"] = "L"
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), question)
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("not-implemented", ("d",))
    assert "wcmp_controller" in issue.message


def test_safe_recorded_table_under_wcmp_answers_directly_and_through_from() -> None:
    doc = _triangle()
    _under_wcmp(doc)
    doc["demands"]["d"]["exclude"] = "L"
    doc["questions"]["fit"]["forwarding"] = {"table": "inst"}
    doc["questions"]["replay"] = {"type": "placement", "demands": "**", "forwarding": {"from": "fit"}}
    model = _recorded(doc, _detour())
    for question in ("fit", "replay"):
        request = n.ask(model, question)
        assert request.replays[0][0].table.name == "inst"
        assert n.attach(model, request, netgraph_replay(request)).studies[0].value("delivered", 0) == [8]
    doc["demands"]["d"]["exclude"] = "bc"
    model = _recorded(doc, _detour())
    for question in ("fit", "replay"):
        with pytest.raises(n.Refused) as error:
            n.ask(model, question)
        (issue,) = error.value.refusals
        assert (issue.rule, issue.elements) == ("rule-refused", ("inst", "d", "bc (B, C)", "B"))


def test_time_refusal_is_specific_to_selected_demands() -> None:
    doc = _triangle()
    doc["demands"]["ordinary"] = {**doc["demands"]["d"]}
    doc["demands"]["d"]["exclude"] = "L"
    doc["questions"]["time"] = {"type": "loss_over_time", "demands": "ordinary", "horizon": 10}
    assert n.ask(n.build_model(doc), "time").demands.exclude == (n.ActionTargets(),)
    doc["questions"]["time"]["demands"] = "d"
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), "time")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("not-implemented", ("time", "d"))
    assert "Time questions cannot use exclude" in issue.message
