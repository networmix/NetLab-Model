"""A pool uses failure-set selection on a built model."""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from test_statement import model_shape

from netlab_model import (
    Place,
    Refusal,
    Refused,
    ask,
    build_model,
    failure_pool,
    read_model,
    select,
    write_model,
)

_NODE_SELECTION = {"nodes": "**", "match": {"attrs.role": ["core", "leaf", "spine"]}}
_LINK_SELECTION = {"links": "**", "match": {"attrs.kind": "fabric"}}


@pytest.fixture
def document() -> dict[str, object]:
    return {
        "network": {
            "nodes": {
                "A": {},
                "B": {},
                "P": {"attrs.role": "core", "nodes": {"core": {"attrs.role": "core"}}},
                "zero": {"count": 0},
            },
            "links": {
                "pair": {
                    "ends": ["A", "B"],
                    "attrs.kind": "fabric",
                    "links": {"wire": {"ends": ["A", "B"], "capacity": 1, "attrs.kind": "fabric"}},
                },
            },
        },
        "physical": {"site": {"physical": {"rack": {}}}},
        "domains": {"risk": {"failure": {}}, "group": {"nodes": "A"}},
        "vars": {"site": "P", "roles": ["core", "leaf", "spine"]},
    }


@pytest.mark.parametrize(
    ("selection", "ordinary", "expected"),
    [
        (_NODE_SELECTION, ["P", "P/core"], ["P/core"]),
        (_LINK_SELECTION, ["pair", "pair/wire"], ["pair/wire"]),
    ],
)
def test_recursive_failure_pool_differs_from_select(
    document: dict[str, object], selection: dict[str, object], ordinary: list[str], expected: list[str]
) -> None:
    model = build_model(document)
    kind = next(iter(selection))
    table = model.tables()[kind]
    assert table.address(select(model, selection).rows) == ordinary
    pool = failure_pool(model, selection)
    assert pool.kind == kind
    assert table.address(pool.rows) == expected


@pytest.mark.parametrize(
    ("selection", "expected"),
    [
        (_NODE_SELECTION, ["P/core"]),
        (_LINK_SELECTION, ["pair/wire"]),
        ({"nodes": "*", "match": {"attrs.role": "core"}}, ["P"]),
        ({"nodes": ["P/core", "/P", "P/**", "zero"]}, ["P", "P/core"]),
        ({"nodes": "$site/core"}, ["P/core"]),
        ({"nodes": {"nodes": "**", "match": {"attrs.role": "$roles"}}}, ["P/core"]),
        ({"links": "pair", "match": {"capacity": 1}}, ["pair"]),
        ({"links": {"link": "pair/wire", "from": "B", "to": "A"}, "from": "A"}, ["pair/wire"]),
        ({"domains": "**"}, ["risk"]),
        ({"domains": "group"}, ["group"]),
        ({"physical": "**"}, ["site", "site/rack"]),
    ],
)
def test_pool_matches_named_failure_set_targets(
    document: dict[str, object], selection: dict[str, object], expected: list[str]
) -> None:
    model = build_model(document)
    explicit = build_model({**document, "failures": {"cut": {**selection, "any": "all"}}})
    kind = next(iter(selection))

    pool = failure_pool(model, selection)
    assert pool.kind == kind
    assert pool.rows.dtype == np.int64
    assert not pool.rows.flags.writeable
    assert model.tables()[kind].address(pool.rows) == expected
    assert pool.rows.tolist() == explicit.failures.relation(kind).targets_at(0).tolist()


def test_weighted_fixture_returns_the_pool_before_picking() -> None:
    model = read_model(Path(__file__).parent / "data" / "statement" / "f-weighted.yaml")
    pool = failure_pool(model, {"links": ["a", "b", "c"]})
    assert pool.kind == "links"
    assert model.links.address(pool.rows) == ["a", "b", "c"]
    assert pool.rows.tolist() == model.failures.relation("links").targets_at(0).tolist()


@pytest.mark.parametrize(
    ("selection", "rule", "message", "elements"),
    [
        (
            {"nodes": "**", "match": {"attrs.role": "absent"}},
            "selection-finds-nothing",
            "nodes selection finds nothing",
            (),
        ),
        ({"links": []}, "selection-finds-nothing", "links selection finds nothing", ()),
        (
            {"nodes": "P/missing"},
            "name-does-not-resolve",
            "reference: 'P/missing' names no record",
            ("P/missing",),
        ),
        (
            {"nodes": "A", "match": {"bogus": 1}},
            "invalid-condition",
            "match has no field 'bogus'",
            ("bogus",),
        ),
        (
            {"links": "pair/wire", "from": "P/core"},
            "not-its-end",
            "'P/core' is not a sending end of pair/wire (A, B). Write an end of each selected link",
            ("pair/wire (A, B)", "P/core"),
        ),
    ],
)
def test_refused_pool_matches_named_failure_set_refusal(
    document: dict[str, object],
    selection: dict[str, object],
    rule: str,
    message: str,
    elements: tuple[str, ...],
) -> None:
    model = build_model(document)
    before = write_model(model), model_shape(model, "full")
    with pytest.raises(Refused) as refused:
        failure_pool(model, selection)
    assert (write_model(model), model_shape(model, "full")) == before
    with pytest.raises(Refused) as explicit:
        build_model({**document, "failures": {"cut": {**selection, "any": "all"}}})

    (issue,) = refused.value.refusals
    (named,) = explicit.value.refusals
    assert (issue.rule, issue.message, issue.elements, issue.missing_rule) == (rule, message, elements, None)
    # A bare selection has neither the declaration's source prefix nor a set name to report.
    assert (
        named.rule == issue.rule
        and named.message == issue.message
        and named.missing_rule == issue.missing_rule
    )
    assert named.elements == (("cut",) if rule == "selection-finds-nothing" else elements)
    assert tuple(place.key_path for place in issue.places) == tuple(
        place.key_path[2:] for place in named.places
    )


def test_pool_leaves_a_wildcard_study_and_every_table_unchanged(document: dict[str, object]) -> None:
    source = {
        **document,
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "questions": {"q": {"type": "max_flow", "source": "A", "destination": "B", "failures": ["*"]}},
        "failures": {"existing": {"nodes": "A"}},
    }
    model = build_model(source)
    before = write_model(model), model_shape(model, "full")
    assert [study.name for study in ask(model, "q").studies] == ["existing"]
    pool = failure_pool(model, _LINK_SELECTION)
    assert pool.kind == "links"
    assert model.links.address(pool.rows) == ["pair/wire"]
    assert (write_model(model), model_shape(model, "full")) == before
    assert [study.name for study in ask(model, "q").studies] == ["existing"]

    with pytest.raises(Refused) as refused:
        build_model({**source, "failures": {"existing": {"nodes": "A"}, "probe": _LINK_SELECTION}})
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "names-two",
        "write an address naming one failure record",
        ("existing", "probe"),
    )


def _failure_refusals_at_selection(error: Refused) -> tuple[Refusal, ...]:
    return tuple(
        replace(
            issue,
            message=issue.message.replace("failures 'cut'", "failure pool"),
            places=tuple(
                replace(place, source="<selection>", key_path=place.key_path[2:]) for place in issue.places
            ),
            elements=() if issue.elements == ("cut",) else issue.elements,
        )
        for issue in error.refusals
    )


@pytest.mark.parametrize(
    ("link", "sender"), [("pair/wire", "$end"), ("pair/wire", "u[$end]"), ("missing", "$end")]
)
def test_unbound_sender_is_refused_before_link_lookup(
    document: dict[str, object], link: str, sender: str
) -> None:
    selection = {"links": link, "from": sender}
    model = build_model(document)
    control = failure_pool(model, {"links": "pair/wire", "from": "A"})
    assert model.links.address(control.rows) == ["pair/wire"]
    before = write_model(model), model_shape(model, "full")
    with pytest.raises(Refused) as declared:
        build_model({**document, "failures": {"cut": selection}})
    with pytest.raises(Refused) as queried:
        failure_pool(model, selection)
    expected = (
        Refusal(
            "unbound-variable",
            f"unbound variable $end in {sender!r}",
            (Place("<selection>", key_path=("from",)),),
        ),
    )
    assert _failure_refusals_at_selection(declared.value) == expected
    assert queried.value.refusals == expected
    assert (write_model(model), model_shape(model, "full")) == before


def test_record_match_is_prepared_before_pool_address_bindings(document: dict[str, object]) -> None:
    model = build_model(document)
    match = {"attrs.role": "$role"}

    def unbound(name: str, path: tuple[str, ...]) -> Refusal:
        return Refusal(
            "unbound-variable",
            f"unbound variable ${name}. Define it in `vars` or bind it in an `expand.vars` column",
            (Place("<selection>", key_path=path),),
        )

    for selection, expected in (
        ({"nodes": "u[$i]", "match": match}, (unbound("role", ("match", "attrs.role")),)),
        (
            {"nodes": {"nodes": "u[$i]", "match": match}},
            (unbound("i", ("nodes", "nodes")), unbound("role", ("nodes", "match", "attrs.role"))),
        ),
    ):
        with pytest.raises(Refused) as declared:
            build_model({**document, "failures": {"cut": selection}})
        with pytest.raises(Refused) as queried:
            failure_pool(model, selection)
        assert _failure_refusals_at_selection(declared.value) == expected
        assert queried.value.refusals == expected


@pytest.mark.parametrize("override", [False, True])
def test_empty_pool_identifies_the_named_condition(document: dict[str, object], override: bool) -> None:
    selection = {"nodes": "**", "match": {"attrs.role": "$role"}}
    good = {**document, "vars": {"role": "core"}}
    model = build_model(good)
    assert model.nodes.address(failure_pool(model, selection).rows) == ["P/core"]
    cut = {"failures": {"cut": selection}}
    if override:
        model = model.with_vars({"role": "missing"})
        with pytest.raises(Refused) as declared:
            build_model({**good, **cut}).with_vars({"role": "missing"})
    else:
        bad = {**document, "vars": {"role": "missing"}}
        model = build_model(bad)
        with pytest.raises(Refused) as declared:
            build_model({**bad, **cut})
    before = write_model(model), model_shape(model, "full")
    with pytest.raises(Refused) as queried:
        failure_pool(model, selection)
    prefix = "with_vars value for $role: " if override else ""
    expected = (
        Refusal(
            "selection-finds-nothing",
            prefix + "nodes selection finds nothing. Read $role ('missing' from vars)",
            () if override else (Place("<selection>", key_path=("nodes",)),),
        ),
    )
    assert _failure_refusals_at_selection(declared.value) == expected
    assert queried.value.refusals == expected
    assert (write_model(model), model_shape(model, "full")) == before


@pytest.mark.parametrize(
    ("malformed", "expected"),
    [
        (
            {"nodes": 42, "match": {"attrs.role": {"bogus": 1}}},
            (
                Refusal(
                    "invalid-condition",
                    "invalid match condition {'bogus': 1}",
                    (Place("<selection>", key_path=("match", "attrs", "role")),),
                ),
                Refusal(
                    "type",
                    "failure pool nodes must name an address",
                    (Place("<selection>", key_path=("nodes",)),),
                ),
            ),
        ),
        (
            {"nodes": None, "match": None},
            tuple(
                Refusal(
                    "null",
                    "null states nothing: leave the key out",
                    (Place("<selection>", key_path=(field,)),),
                )
                for field in ("match", "nodes")
            ),
        ),
    ],
)
def test_malformed_fields_are_refused_in_the_same_order(
    document: dict[str, object], malformed: dict[str, object], expected: tuple[Refusal, ...]
) -> None:
    model = build_model(document)
    for selection in (malformed, dict(reversed(malformed.items()))):
        with pytest.raises(Refused) as declared:
            build_model({**document, "failures": {"cut": selection}})
        with pytest.raises(Refused) as queried:
            failure_pool(model, selection)
        assert _failure_refusals_at_selection(declared.value) == expected
        assert queried.value.refusals == expected


@pytest.mark.parametrize(
    ("selection", "kind"),
    [
        ({"nodes": "**", "match": {"attrs.kind": "nowhere"}}, "nodes"),
        ({"links": "**", "match": {"attrs.kind": "nowhere"}, "from": "A"}, "links"),
    ],
)
def test_an_empty_pool_is_refused_unless_it_is_allowed(
    document: dict[str, object], selection: dict[str, object], kind: str
) -> None:
    model = build_model(document)
    with pytest.raises(Refused) as refused:
        failure_pool(model, selection)
    assert [issue.rule for issue in refused.value.refusals] == ["selection-finds-nothing"]
    pool = failure_pool(model, selection, allow_empty=True)
    assert (pool.kind, pool.rows.dtype, list(pool.rows)) == (kind, "int64", [])


@pytest.mark.parametrize(
    ("selection", "rule"),
    [
        ({"nodes": "P/missing"}, "name-does-not-resolve"),
        ({"nodes": "A", "match": {"bogus": 1}}, "invalid-condition"),
        ({"links": "**", "match": {"attrs.kind": "nowhere"}, "from": "Typo"}, "name-does-not-resolve"),
        # Two nodes, each of which could be the sender.
        ({"links": "**", "match": {"attrs.kind": "nowhere"}, "from": "P/**"}, "names-two"),
        ({"links": "**", "match": {"attrs.kind": "nowhere"}, "from": 1}, "type"),
    ],
)
def test_a_mistake_in_a_selection_is_no_empty_pool(
    document: dict[str, object], selection: dict[str, object], rule: str
) -> None:
    with pytest.raises(Refused) as refused:
        failure_pool(build_model(document), selection, allow_empty=True)
    assert [issue.rule for issue in refused.value.refusals] == [rule]
