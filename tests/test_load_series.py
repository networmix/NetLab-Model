"""Select link directions for a time study and carry its load series or the reason they are missing."""

from dataclasses import replace
from fractions import Fraction
from typing import Any, cast

import pytest
from test_answers_document import VERSIONS, static
from test_time_attach import e1_model, e1_rows

import netlab_model as n

NET: dict[str, Any] = {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}


def network(
    links: dict[str, Any], *, nodes: dict[str, Any] | None = None, domains: dict[str, Any] | None = None
) -> n.RequestNetwork:
    document: dict[str, Any] = {
        "network": {"nodes": nodes or {name: {} for name in "ABCD"}, "links": links},
        "domains": {"net": NET} if domains is None else domains,
    }
    return n.resolved_network(n.build_model(document))


def link(a: Any, b: Any, **fields: Any) -> dict[str, Any]:
    return {"ends": [a, b], "capacity": 10, **fields}


def selected(roster: tuple[n.LoadRoster, ...] | None) -> list[tuple[str, ...]]:
    assert roster is not None
    (scope,) = roster
    assert scope.scope == ("domain", "net")
    return [tuple(direction) for direction in scope.directions]


def test_a_selection_gives_both_sides_of_each_listed_wire_in_address_order() -> None:
    # Ten members separate numeric order from text order, and D-A is written against address order.
    net = network({"D-A": link("D", "A"), "pair": link("A", "B", count=10), "B-C": link("B", "C")})
    assert net.bind_loads(False) is None
    assert selected(net.bind_loads(("pair[10]", "D-A", "pair[2]"))) == [
        ("D-A", "A", "D"),
        ("D-A", "D", "A"),
        ("pair[2]", "A", "B"),
        ("pair[2]", "B", "A"),
        ("pair[10]", "A", "B"),
        ("pair[10]", "B", "A"),
    ]
    everything = selected(net.bind_loads(True))
    assert len(everything) == 2 * 12
    assert everything[:4] == [("B-C", "B", "C"), ("B-C", "C", "B"), ("D-A", "A", "D"), ("D-A", "D", "A")]
    assert [key[0] for key in everything[4::2]] == [f"pair[{i}]" for i in range(1, 11)]


def test_one_link_address_selects_all_its_wires() -> None:
    net = network({"up": link("A", ["C", "B"]), "B-C": link("B", "C")})
    assert selected(net.bind_loads(("up",))) == [
        ("up", "A", "B"),
        ("up", "A", "C"),
        ("up", "B", "A"),
        ("up", "C", "A"),
    ]


def test_a_blueprint_and_its_flat_form_give_the_same_roster() -> None:
    site: dict[str, Any] = {"nodes": {"a": {}, "b": {}}, "links": {"ab": link("a", "b", count=2)}}
    document: dict[str, Any] = {
        "blueprints": {"site": site},
        "network": {"nodes": {"x": {"blueprint": "site"}}},
        "domains": {"net": NET},
    }
    roster = n.resolved_network(n.build_model(document)).bind_loads(True)
    assert selected(roster) == [
        ("x/ab[1]", "x/a", "x/b"),
        ("x/ab[1]", "x/b", "x/a"),
        ("x/ab[2]", "x/a", "x/b"),
        ("x/ab[2]", "x/b", "x/a"),
    ]
    assert network({}, nodes={"x": site}).bind_loads(True) == roster


def test_every_wire_of_a_network_without_wires_is_an_empty_roster() -> None:
    net = network({}, nodes={"A": {}})
    assert net.bind_loads(True) == (n.LoadRoster(("domain", "net"), ()),)


@pytest.mark.parametrize(
    ("loads", "rule", "elements"),
    [
        ((), "range", ()),
        (["A-B"], "type", ()),
        ("A-B", "type", ()),
        (1, "type", ()),
        (0, "type", ()),
        (None, "type", ()),
        (("A-B", 3), "type", ()),
        (("A-B", "pair[1]", "A-B"), "stated-twice", ("A-B",)),
        (("A-B", "nope"), "name-does-not-resolve", ("nope",)),
        (("pair",), "name-does-not-resolve", ("pair",)),
        (("pair[3]",), "name-does-not-resolve", ("pair[3]",)),
        (("/A-B",), "name-does-not-resolve", ("/A-B",)),
        (("*",), "name-does-not-resolve", ("*",)),
    ],
)
def test_a_selection_that_does_not_name_wires_is_refused(
    loads: Any, rule: str, elements: tuple[str, ...]
) -> None:
    net = network({"A-B": link("A", "B"), "pair": link("A", "B", count=2)})
    assert len(selected(net.bind_loads(("A-B", "pair[1]")))) == 4
    with pytest.raises(n.Refused) as caught:
        net.bind_loads(loads)
    (refusal,) = caught.value.refusals
    assert (refusal.rule, refusal.elements) == (rule, elements)


def test_every_unknown_address_is_reported() -> None:
    with pytest.raises(n.Refused) as caught:
        network({"A-B": link("A", "B")}).bind_loads(("x", "A-B", "y"))
    assert [refusal.elements for refusal in caught.value.refusals] == [("x",), ("y",)]


def test_two_wires_with_one_key_are_refused_only_when_selected() -> None:
    # The node H and the link holder H each hold a link x between the same two nodes.
    net = network(
        {
            "H": {"ends": ["H/A", "H/B"], "links": {"x": {"capacity": 20}}},
            "other": link("H/A", "H/B"),
        },
        nodes={"H": {"nodes": {"A": {}, "B": {}}, "links": {"x": link("A", "B")}}},
    )
    assert selected(net.bind_loads(("other",))) == [("other", "H/A", "H/B"), ("other", "H/B", "H/A")]
    selections: tuple[bool | tuple[str, ...], ...] = (True, ("H/x",))
    for loads in selections:
        with pytest.raises(n.Refused) as caught:
            net.bind_loads(loads)
        (refusal,) = caught.value.refusals
        assert (refusal.rule, refusal.elements) == ("names-two", ("H/x",))


@pytest.mark.parametrize(
    ("domains", "elements"),
    [
        ({}, ()),
        ({"shared-risk": {"nodes": "**"}}, ()),
        ({"net": {**NET, "nodes": ["A", "B", "C"]}, "east": {**NET, "nodes": ["C", "D"]}}, ("east", "net")),
        ({"net": {**NET, "nodes": ["A", "B", "C"]}}, ("D",)),
    ],
)
def test_loads_need_one_routing_domain_that_holds_every_router(
    domains: dict[str, Any], elements: tuple[str, ...]
) -> None:
    links = {"A-B": link("A", "B")}
    beside_a_failure_domain = {"net": NET, "shared-risk": {"nodes": ["A", "B"]}}
    assert len(selected(network(links, domains=beside_a_failure_domain).bind_loads(("A-B",)))) == 2
    net = network(links, domains=domains)
    assert net.bind_loads(False) is None
    for loads in (True, ("A-B",)):
        with pytest.raises(n.Refused) as caught:
            net.bind_loads(loads)
        (refusal,) = caught.value.refusals
        assert (refusal.rule, refusal.elements) == ("no-forwarding", elements)


def diamond() -> tuple[n.Model, n.Request, tuple[n.TimeRunResult, ...]]:
    model = e1_model()
    request = n.ask(model, "loss")
    return model, request, e1_rows(request)


def limited(
    request: n.Request, runs: tuple[n.TimeRunResult, ...], context: Any, **study: Any
) -> n.Result[n.TimeStudy]:
    return n.Result(
        request.token,
        Fraction(1),
        (n.TimeStudy(runs, **study),),
        load_size_limit=n.LoadSizeLimit("rows", 6, "row", context),
    )


def test_attach_keeps_each_series_with_its_run() -> None:
    model, request, (control, cut) = diamond()
    scopes = request.network.bind_loads(("A-C",))
    assert scopes is not None
    end, install = Fraction(1, 10), Fraction(1, 20)
    idle = (n.LoadInterval(0, end, 0, 11),)
    before = (n.LoadSeries(("domain", "net"), ((n.LoadInterval(0, end, 5, 11),), idle)),)
    rerouted = (n.LoadInterval(0, install, 5, 11), n.LoadInterval(install, end, 10, 11))
    after = (n.LoadSeries(("domain", "net"), (rerouted, idle)),)
    # The runs arrive against the plan's order.
    supplied = n.TimeStudy((replace(cut, loads=after), replace(control, loads=before)), scopes=scopes)
    (study,) = n.attach(model, request, n.Result(request.token, Fraction(1), (supplied,))).studies
    assert (study.scopes, study.load_basis) == (scopes, "traffic")
    assert [(run.context["case"], run.loads) for run in study.runs] == [(0, before), (1, after)]
    assert after[0].directions[0][1].value == 10
    (plain,) = n.attach(
        model, request, n.Result(request.token, Fraction(1), (n.TimeStudy((control, cut)),))
    ).studies
    assert (plain.scopes, plain.load_basis, [run.loads for run in plain.runs]) == (None, None, [None, None])
    assert [run.record() for run in study.runs] == [run.record() for run in plain.runs]


def test_a_size_limit_reaches_the_answer_and_leaves_the_document_unchanged() -> None:
    model, request, runs = diamond()
    versions = {"netlab-sim": "sim"}
    plain = n.attach(model, request, n.Result(request.token, Fraction(1), (n.TimeStudy(runs),)))
    assert plain.load_size_limit is None
    question = {key: runs[0].context[key] for key in ("model", "question")}
    for context in (runs[1].context, question):
        answer = n.attach(model, request, limited(request, runs, context))
        limit = answer.load_size_limit
        assert limit is not None
        assert (limit.reason, limit.name, limit.value, limit.unit) == ("size_limit", "rows", 6, "row")
        assert limit.context == context and "fewer links" in limit.advice
        assert n.project_answers(model, [answer], versions=versions) == n.project_answers(
            model, [plain], versions=versions
        )


def test_a_static_result_carries_no_size_limit() -> None:
    document: dict[str, Any] = {
        "network": {"nodes": {"A": {}, "B": {}}, "links": {"A-B": link("A", "B")}},
        "domains": {"net": NET},
        "demands": {"d": {"source": "A", "destination": "B", "rate": 1}},
        "questions": {"fits": {"type": "placement", "demands": "d"}},
    }
    model = n.build_model(document)
    request = n.ask(model, "fits")
    limit = n.LoadSizeLimit("rows", 6, "row", {"question": "fits"})
    with pytest.raises(ValueError, match="only a time result carries a load size limit"):
        n.attach(
            model, request, n.Result[n.ResultStudy](request.token, Fraction(1), (), load_size_limit=limit)
        )


def test_a_static_answer_with_a_size_limit_is_not_projected() -> None:
    model, request, result = static()
    answer = n.attach(model, request, result)
    assert n.project_answers(model, [answer], versions=VERSIONS)["schema"] == "netlab-answers/2"
    limit = n.LoadSizeLimit("rows", 6, "row", {"question": request.question})
    with pytest.raises(ValueError, match="only a time answer carries a load size limit"):
        n.project_answers(model, [replace(answer, load_size_limit=limit)], versions=VERSIONS)


def test_a_size_limit_is_a_load_size_limit() -> None:
    model, request, runs = diamond()
    # A run has a context of its own, which names one of the answer's runs.
    wrong: Any = runs[1]
    result = n.Result(request.token, Fraction(1), (n.TimeStudy(runs),))
    with pytest.raises(ValueError, match="expected a LoadSizeLimit, not TimeRunResult"):
        n.attach(model, request, replace(result, load_size_limit=wrong))
    answer = n.attach(model, request, result)
    with pytest.raises(ValueError, match="expected a LoadSizeLimit, not TimeRunResult"):
        n.project_answers(model, [replace(answer, load_size_limit=wrong)], versions={"netlab-sim": "sim"})


def test_a_size_limit_of_another_model_document_is_not_projected() -> None:
    model, request, runs = diamond()
    answer = n.attach(model, request, limited(request, runs, runs[1].context))
    # Another question leaves the network, and so its digest, as it was, but changes the document.
    authored: Any = n.model_document(model)
    authored["questions"]["again"] = authored["questions"]["loss"]
    other = n.build_model(authored)
    asked = n.ask(other, "loss")
    rows = e1_rows(asked)
    context = {key: rows[0].context[key] for key in ("model", "question")}
    foreign = n.attach(other, asked, limited(asked, rows, context))
    assert foreign.view_digest == answer.view_digest and foreign.document_digest != answer.document_digest
    mixed = replace(foreign, request=request, studies=answer.studies)
    with pytest.raises(ValueError, match="the answer belongs to another model document"):
        n.project_answers(model, [mixed], versions={"netlab-sim": "sim"})


@pytest.mark.parametrize("case", [1, 1.0, Fraction(1)])
def test_a_size_limit_owns_its_runs_context(case: Any) -> None:
    model, request, runs = diamond()
    given = {**runs[1].context, "case": case}
    answer = n.attach(model, request, limited(request, runs, given))
    given["case"] = 999
    assert answer.load_size_limit is not None
    kept = answer.load_size_limit.context["case"]
    assert (type(kept), kept) == (int, 1)
    with pytest.raises(TypeError):
        cast(dict[str, Any], answer.load_size_limit.context)["case"] = 999


@pytest.mark.parametrize("change", [{"case": 7}, {"case": True}, {"question": "other"}, {"occurrence": 0}])
def test_a_size_limit_names_the_question_or_one_of_its_runs(change: dict[str, Any]) -> None:
    model, request, runs = diamond()
    with pytest.raises(ValueError, match="names neither this question nor one of its runs$"):
        n.attach(model, request, limited(request, runs, {**runs[1].context, **change}))


@pytest.mark.parametrize(
    "change", [{"name": ""}, {"value": -1}, {"value": True}, {"value": 6.0}, {"unit": " "}, {"context": None}]
)
def test_a_size_limit_refuses_a_field_without_a_usable_value(change: dict[str, Any]) -> None:
    fields: dict[str, Any] = {"name": "rows", "value": 6, "unit": "row", "context": {}}
    assert n.LoadSizeLimit(**fields).value == 6
    with pytest.raises(ValueError, match=f"load size limit {next(iter(change))}"):
        n.LoadSizeLimit(**{**fields, **change})


def test_series_and_a_size_limit_exclude_each_other() -> None:
    model, request, runs = diamond()
    scopes = request.network.bind_loads(("A-C",))
    series = (n.LoadSeries(("domain", "net"), ((), ())),)
    loaded = tuple(replace(run, loads=series) for run in runs)
    for rows, roster in ((runs, scopes), (loaded, None)):
        with pytest.raises(ValueError, match="either load series or the size limit"):
            n.attach(model, request, limited(request, rows, runs[1].context, scopes=roster))
    answer = n.attach(model, request, limited(request, runs, runs[1].context))
    changed = replace(answer, studies=(replace(answer.studies[0], scopes=scopes),))
    with pytest.raises(ValueError, match="either load series or the size limit"):
        n.project_answers(model, [changed], versions={"netlab-sim": "sim"})
