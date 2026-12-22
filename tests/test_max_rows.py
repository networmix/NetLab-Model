"""A build refuses the size that would be allocated, with the declaring place."""

from collections.abc import Callable
from pathlib import Path
from zipfile import ZipFile

import pytest

from netlab_model import (
    Refused,
    Results,
    build_model,
    build_results,
    load_model,
    model_document,
    read_model,
    read_results,
    save_model,
    view_digest,
    write_model,
)


@pytest.mark.parametrize(
    ("text", "limit", "kind", "rows", "culprit", "line", "column", "where"),
    [
        pytest.param(
            "vars: {width: 6}\nnetwork:\n  nodes:\n    a: {count: $width}\n"
            "    'a[1]': {attrs: {role: leaf}}\n",
            6,
            "nodes",
            6,
            "a",
            4,
            16,
            "family 'a' would build",
            id="count-axis",
        ),
        pytest.param(
            "network:\n  nodes:\n    a: {expand: {vars: [{x: [1, 2]}, {y: [3, 4, 5]}]}}\n",
            6,
            "nodes",
            6,
            "a",
            3,
            17,
            "expansion",
            id="expand-axis",
        ),
        pytest.param(
            "network:\n  nodes:\n    west:\n      count: 2\n      nodes:\n        leaf: {count: 3}\n",
            8,
            "nodes",
            8,
            "west/leaf",
            6,
            23,
            "largest family 'west/leaf'",
            id="nested-table",
        ),
        pytest.param(
            "network:\n  nodes:\n    leaf: {count: 5}\n    hub: {}\n",
            6,
            "nodes",
            6,
            "leaf",
            3,
            19,
            "largest family 'leaf'",
            id="table-largest",
        ),
        pytest.param(
            "network:\n  nodes: {a: {count: 2}, b: {}}\n"
            "  links:\n    w: {ends: [[a, a, a], b], capacity: 1}\n",
            6,
            "links",
            2,
            "w",
            4,
            16,
            "link 'w' end",
            id="concat-ends",
        ),
        pytest.param(
            "network:\n  nodes: {a: {count: 4}, b: {}}\n"
            "  links:\n    big: {ends: [a, b], capacity: 1}\n"
            "    tiny: {count: 2, ends: ['a[1]', b], capacity: 1}\n",
            6,
            "links",
            6,
            "big",
            4,
            17,
            "largest family 'big'",
            id="sum-pairs",
        ),
        pytest.param(
            "network:\n  nodes: {a: {count: 2}, b: {count: 2}}\n"
            "  links:\n    first: {ends: ['a[1]', 'b[1]'], capacity: 1}\n"
            "    paired: {count: 2, ends: ['a[$i]', 'b[$i]'], capacity: 1}\n",
            5,
            "links",
            5,
            "paired",
            5,
            30,
            "largest family 'paired'",
            id="shared-index",
        ),
        pytest.param(
            "network:\n  nodes: {a: {count: 2}, b: {}}\n"
            "demands:\n  d: {count: 3, source: a, destination: b, rate: 1, mode: combine}\n",
            6,
            "demands",
            3,
            "d",
            4,
            25,
            "demands source",
            id="traffic",
        ),
        pytest.param(
            "network:\n  nodes: {a: {count: 2}, b: {}}\n"
            "questions:\n  q: {count: 3, type: max_flow, source: a, destination: b, mode: combine}\n",
            6,
            "questions",
            3,
            "q",
            4,
            41,
            "questions source",
            id="question",
        ),
    ],
)
def test_max_rows(
    tmp_path: Path,
    text: str,
    limit: int,
    kind: str,
    rows: int,
    culprit: str,
    line: int,
    column: int,
    where: str,
) -> None:
    path = tmp_path / "model.yaml"
    path.write_text(text)
    assert len(read_model(path, max_rows=limit).tables()[kind]) == rows
    with pytest.raises(Refused) as refused:
        read_model(path, max_rows=limit - 1)
    (issue,) = refused.value.refusals
    assert issue.rule == "too-large"
    assert where in issue.message
    assert culprit in issue.message
    size = (
        f"up to {limit} combinations of ends"
        if kind == "links" and where.startswith("largest family")
        else f"{limit} rows"
    )
    assert f"{size} (max_rows={limit - 1})" in issue.message
    assert "Reduce" in issue.message and "pass a larger max_rows" in issue.message
    (place,) = issue.places
    assert (place.source, place.line, place.column) == (str(path), line, column)


def test_edits_inherit_limit_and_storage_restores_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import netlab_model._model as core

    document = {
        "vars": {"width": 1, "step": 0.01},
        "network": {
            "nodes": {"a": {"count": "$width"}, "b": {}},
            "links": {"ab": {"ends": ["a[1]", "b"], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a[1]", "destination": "b", "rate": 1}},
        "failures": {"any": {"links": "**", "any": 1}},
        "questions": {
            "most": {"type": "max_scale", "demands": "d", "resolution": "$step"},
            "placed": {"type": "placement", "demands": "d", "failures": "any", "iterations": 2, "seed": 11},
        },
    }
    capped = build_model(document, max_rows=3)
    same = build_model(document)
    assert capped == same
    assert write_model(capped) == write_model(same)
    assert view_digest(capped) == view_digest(same)
    limited, default = tmp_path / "limited.netlab", tmp_path / "default.netlab"
    save_model(capped, limited)
    save_model(same, default)
    with ZipFile(limited) as low, ZipFile(default) as high:
        assert low.namelist() == high.namelist()
        assert {name: low.read(name) for name in low.namelist()} == {
            name: high.read(name) for name in high.namelist()
        }
    monkeypatch.setattr(core, "DEFAULT_MAX_ROWS", 4)
    opened = load_model(limited)
    assert opened == capped
    with pytest.raises(Refused, match="pass a larger max_rows"):
        opened.with_vars({"width": 4})
    assert len(build_model(model_document(opened), max_rows=5).with_vars({"width": 4}).nodes) == 5

    seeded = capped.with_seed("placed", 12)
    fast = seeded.with_vars({"step": 0.02})
    assert seeded.nodes is capped.nodes and fast.nodes is capped.nodes
    rebuilt = fast.with_vars({"width": 2})
    assert len(rebuilt.nodes) == 3 and rebuilt.nodes is not capped.nodes
    for model in (capped, seeded, fast, rebuilt.with_seed("placed", 13)):
        with pytest.raises(Refused) as refused:
            model.with_vars({"width": 4})
        (issue,) = refused.value.refusals
        assert issue.rule == "too-large"
        assert issue.elements == ("a",)
        assert not issue.places
        assert issue.message.startswith("with_vars value for $width:")
        assert "4 rows (max_rows=3)" in issue.message


@pytest.mark.parametrize(("value", "rule"), [(False, "type"), (1.0, "type"), (0, "range"), (-1, "range")])
def test_max_rows_requires_positive_integer(value: int, rule: str) -> None:
    with pytest.raises(Refused) as refused:
        build_model({}, max_rows=value)
    assert refused.value.refusals[0].rule == rule
    assert len(build_model({"network": {"nodes": {"a": {}}}}, max_rows=1).nodes) == 1


def test_results_table_limit(tmp_path: Path) -> None:
    document: dict[str, object] = {"results": {"r": {"count": 2}}}
    path = tmp_path / "results.yaml"
    path.write_text("results:\n  r: {count: 2}\n")
    readers: tuple[Callable[[int], Results], ...] = (
        lambda n: build_results(document, max_rows=n),
        lambda n: read_results(path, max_rows=n),
    )
    for run in readers:
        assert len(run(2).results) == 2
        with pytest.raises(Refused) as refused:
            run(1)
        assert refused.value.refusals[0].rule == "too-large"


def test_ragged_end_blocks_are_counted_by_their_longest_row() -> None:
    from numpy import array, int64

    from netlab_model import Place
    from netlab_model._address_resolution import ContextRows, merge_context_rows
    from netlab_model._records import Entry
    from netlab_model._size import TooLarge, row_limit

    blocks = [
        ContextRows(array([[0, 1, 2]], dtype=int64), array([0], dtype=int64)),
        ContextRows(array([[3]], dtype=int64), array([1], dtype=int64)),
    ]
    entry = Entry("a/**", Place("model.yaml", 3, 5))
    token = row_limit.set(6)
    try:
        merged = merge_context_rows(blocks, 2, entry, "link 'wire' end")
        assert merged.tolist() == [[0, 1, 2], [3, -1, -1]]
        row_limit.set(5)
        with pytest.raises(TooLarge) as refused:
            merge_context_rows(blocks, 2, entry, "link 'wire' end")
        (issue,) = refused.value.refusals
        assert issue.rule == "too-large" and issue.places == (entry.place,)
        assert "link 'wire' end would build 6 rows (max_rows=5)" in issue.message
    finally:
        row_limit.reset(token)


def test_a_built_model_is_read_without_the_limit() -> None:
    from netlab_model._size import row_limit

    before = row_limit.get()
    assert before > 10**400
    for limit in (1, 2):
        try:
            build_model({"network": {"nodes": {"a": {"count": 2}}}}, max_rows=limit)
        except Refused:
            assert limit == 1
        assert row_limit.get() == before


@pytest.mark.parametrize("kind", ["nodes", "links", "demands"])
def test_largest_family_includes_keyed_partitions(kind: str) -> None:
    fields: dict[str, object] = {}
    if kind == "links":
        fields.update(ends=["x", "y"], capacity=1)
    if kind == "demands":
        fields.update(source="x", destination="y", rate=1, mode="combine")
    records = {
        "big": {"count": 4, **fields},
        "big[1]": {"attrs": {"special": True}},
        "big[2]": {"attrs": {"special": True}},
        "small": {"count": 3, **fields},
    }
    topology = {"nodes": {"x": {"count": 2}, "y": {}}}
    if kind == "nodes":
        document, limit = {"network": {"nodes": records}}, 7
    elif kind == "links":
        document, limit = {"network": {**topology, "links": records}}, 14
    else:
        document, limit = {"network": topology, "demands": records}, 14
    assert len(build_model(document, max_rows=limit).tables()[kind]) == (14 if kind == "links" else 7)
    with pytest.raises(Refused) as refused:
        build_model(document, max_rows=limit - 1)
    (issue,) = refused.value.refusals
    assert issue.rule == "too-large"
    assert issue.elements == ("big",)
    size = f"up to {limit} combinations of ends" if kind == "links" else f"{limit} rows"
    assert f"{size} (max_rows={limit - 1})" in issue.message
    assert "big" in str(issue.places[0])


@pytest.mark.parametrize("kind", ["domains", "failures"])
def test_declared_membership_limit(kind: str) -> None:
    member: dict[str, object] = {"count": 10, "nodes": "a"}
    if kind == "failures":
        member["any"] = 1
    document = {"network": {"nodes": {"a": {"count": 20}}}, kind: {"d": member}}
    assert len(build_model(document, max_rows=200).tables()[kind].relation("nodes").targets) == 200
    with pytest.raises(Refused) as refused:
        build_model(document, max_rows=199)
    (issue,) = refused.value.refusals
    assert issue.rule == "too-large" and issue.places
    assert f"{kind} nodes (largest family 'd') would build 200 rows" in issue.message


def test_repeated_domain_rule_counts_its_members_again() -> None:
    rule = {"domains": "d", "set": {"nodes": "a"}}
    document = {
        "network": {"nodes": {"a": {"count": 20}, "x": {}}},
        "domains": {"d": {"count": 10, "nodes": "x"}},
        "rules": [rule, rule],
    }
    assert len(build_model(document, max_rows=410).domains.relation("nodes").targets) == 210
    with pytest.raises(Refused, match="domains nodes would build 410 rows") as refused:
        build_model(document, max_rows=409)
    assert refused.value.refusals[0].rule == "too-large"


def test_overlapping_keyed_edits_do_not_add_rows() -> None:
    document = {
        "network": {
            "nodes": {
                "a": {"count": 20},
                "a[1..15]": {"attrs": {"k": 1}},
                "a[2..20]": {"attrs": {"m": 1}},
                "a[3..18]": {"attrs": {"n": 1}},
            }
        }
    }
    assert len(build_model(document, max_rows=20).nodes) == 20


def test_an_oversized_family_is_not_reported_as_a_missing_name() -> None:
    document = {
        "network": {"nodes": {"g": {"count": 5, "nodes": {"l": {"count": 5}}}, "x": {}}},
        "domains": {"d": {"nodes": "x"}},
        "rules": [{"domains": "d", "set": {"nodes": "g[1]/l[1]"}}],
    }
    assert len(build_model(document, max_rows=31).nodes) == 31
    with pytest.raises(Refused) as refused:
        build_model(document, max_rows=28)
    (issue,) = refused.value.refusals
    assert issue.rule == "too-large" and issue.elements == ("g/l",)


_NETWORK: dict[str, object] = {
    "nodes": {"a": {"count": 10}, "x": {}},
    "links": {"w": {"ends": ["a[1]", "x"], "capacity": 1}},
}
_ROUTED = {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}}
_DEMAND = {"source": "a[1]", "destination": "x", "rate": 1}
_CONTEXTS = {"expand": {"vars": [{"p": [1]}]}, "count": 10}


@pytest.mark.parametrize(
    ("document", "limit", "words"),
    [
        pytest.param(
            {
                "failures": {
                    "p": {"count": 10, "modes": [{"weight": 1, "failures": [{"nodes": "a", "any": 1}]}]}
                }
            },
            100,
            "failure policy members",
            id="policy",
        ),
        pytest.param(
            {
                "domains": _ROUTED,
                "demands": {"d": {"count": 10, **_DEMAND}},
                "questions": {"q": {"count": 10, "type": "placement"}},
                "rules": [{"questions": "q", "set": {"demands": "d"}}],
            },
            100,
            "questions demands",
            id="assigned-demands",
        ),
        pytest.param(
            {
                "domains": _ROUTED,
                "questions": {
                    "q": {
                        "expand": {"vars": [{"t": ["max_flow"]}]},
                        "count": 10,
                        "type": "$t",
                        "source": "a",
                        "destination": "x",
                        "mode": "combine",
                    }
                },
            },
            100,
            "source would build",
            id="question-type-from-a-column",
        ),
        pytest.param(
            {
                "domains": _ROUTED,
                "demands": {
                    "s": {"count": 1, "demands": {"u": {"count": 5, **_DEMAND}, "v": {"count": 5, **_DEMAND}}}
                },
                "questions": {"q": {**_CONTEXTS, "type": "placement", "demands": "s[$p]"}},
            },
            100,
            "question 'q' demands",
            id="demand-sets",
        ),
    ],
)
def test_selections_repeated_by_their_reader(document: dict[str, object], limit: int, words: str) -> None:
    document = {"network": _NETWORK, **document}
    build_model(document, max_rows=limit)
    with pytest.raises(Refused, match=words) as refused:
        build_model(document, max_rows=limit - 1)
    (issue,) = refused.value.refusals
    assert issue.rule == "too-large" and issue.places
    assert f"build {limit} rows" in issue.message


def test_domain_contents_include_transitive_membership() -> None:
    document = {
        "network": {"nodes": {"a": {"count": 20}}},
        "domains": {"outer": {"count": 10, "domains": "inner"}, "inner": {"nodes": "a"}},
    }
    assert len(build_model(document, max_rows=220).domains.relation("contains_nodes").targets) == 220
    with pytest.raises(Refused, match="domains contains_nodes would build 220 rows") as refused:
        build_model(document, max_rows=219)
    assert refused.value.refusals[0].rule == "too-large"


def test_rule_expansion_limit() -> None:
    values = [f"v{i}" for i in range(6)]
    document: dict[str, object] = {
        "network": {"nodes": {"x": {}}},
        "rules": [
            {
                "expand": {"vars": [{"p": values}, {"q": values}, {"t": values}]},
                "nodes": "x",
                "set": {"attrs.k": 1},
            }
        ],
    }
    assert len(build_model(document, max_rows=216).nodes) == 1
    with pytest.raises(Refused, match="rule expansion would build 216 rows") as refused:
        build_model(document, max_rows=215)
    (issue,) = refused.value.refusals
    assert issue.rule == "too-large" and issue.places


def test_oversized_expansion_is_reported_before_unresolved_ends() -> None:
    document = {
        "network": {
            "nodes": {"a": {"expand": {"vars": [{"p": list(range(6))}]}}, "x": {}},
            "links": {"w": {"ends": ["a", "x"], "capacity": 1}},
        }
    }
    with pytest.raises(Refused) as refused:
        build_model(document, max_rows=5)
    assert refused.value.refusals[0].rule == "too-large"


@pytest.mark.parametrize("kind", ["demands", "links"])
def test_bound_match_checks_one_member_at_a_time(kind: str) -> None:
    expand = {"vars": [{"s": [f"s{i}" for i in range(20)]}]}
    pick = {"nodes": "r", "match": {"attrs.site": "$s"}}
    network: dict[str, object] = {
        "nodes": {"r": {"expand": expand, "attrs": {"site": "$s"}}, "core": {}},
        "links": {"z": {"ends": ["r[s1]", "core"], "capacity": 1}},
    }
    if kind == "links":
        network["links"] = {"up": {"expand": expand, "ends": [pick, "core"], "capacity": 1}}
        document = {"network": network}
    else:
        document = {
            "network": network,
            "demands": {"up": {"expand": expand, "source": pick, "destination": "core", "rate": 1}},
        }
    assert len(build_model(document, max_rows=21).tables()[kind]) == 20


@pytest.mark.parametrize(("source", "size"), [(["a[$p]", "a"], 2100), ("pod[$p]/l", 1000)])
def test_bound_demand_refused_before_endpoint_matrix(source: object, size: int) -> None:
    document = {
        "network": {
            "nodes": {
                "a": {"count": 20},
                "pod": {"count": 2, "nodes": {"l": {"count": 10}}},
                "x": {},
            }
        },
        "demands": {
            "d": {
                "expand": {"vars": [{"p": [1]}]},
                "count": 100,
                "source": source,
                "destination": "x",
                "rate": 1,
            }
        },
    }
    with pytest.raises(Refused, match=f"would build {size} rows") as refused:
        build_model(document, max_rows=200)
    assert refused.value.refusals[0].rule == "too-large"


def test_nested_match_checks_its_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    import netlab_model._selection as selection

    def unexpected_match() -> None:
        pytest.fail("the oversized match reached matrix evaluation")

    pick = {"nodes": "a", "match": {"attrs.z": 1}}
    document = {
        "network": {"nodes": {"a": {"count": 20, "attrs": {"z": 1}}}},
        "failures": {"g": {"count": 20, "failures": {"f": {"nodes": pick, "any": 1}}}},
    }
    assert len(build_model(document, max_rows=400).failures) == 40
    monkeypatch.setattr(selection, "_scoped_match", unexpected_match)
    with pytest.raises(Refused, match="selection would build 400 rows") as refused:
        build_model(document, max_rows=399)
    assert refused.value.refusals[0].rule == "too-large"


def test_grouped_columns_are_counted_across_holders() -> None:
    leaf = {"expand": {"vars": [{"g": {"nodes": "/a", "group_by": "attrs.site"}}]}}
    a = {"expand": {"vars": [{"s": [f"s{i}" for i in range(20)]}]}, "attrs": {"site": "$s"}}
    document = {"network": {"nodes": {"a": a, "pod": {"count": 20, "nodes": {"l": leaf}}}}}
    assert len(build_model(document, max_rows=440).nodes) == 440
    with pytest.raises(Refused, match="expansion columns would build 120 rows") as refused:
        build_model(document, max_rows=100)
    assert refused.value.refusals[0].rule == "too-large"


def test_bound_link_selection_checks_wire_matrix() -> None:
    document = {
        "network": {
            "nodes": {"a": {"count": 20}, "x": {}},
            "links": {"w": {"count": 1, "ends": ["a", "x"], "capacity": 1}},
        },
        "failures": {"f": {"expand": {"vars": [{"p": [1]}]}, "count": 20, "links": "w[$p]", "any": 1}},
    }
    assert len(build_model(document, max_rows=400).failures.relation("links").targets) == 400
    with pytest.raises(Refused, match="reference would build 400 rows") as refused:
        build_model(document, max_rows=399)
    assert refused.value.refusals[0].rule == "too-large"


def test_routing_end_names_are_counted_per_wire() -> None:
    document: dict[str, object] = {
        "network": {
            "nodes": {"a": {}, "b": {"count": 20}, "extra": {"count": 4}},
            "links": {"w": {"ends": ["a", "b"], "capacity": 1}},
        },
        "domains": {
            f"d{i}": {"nodes": ["a", f"extra[{i}]"], "forwarding": {"routing": "shortest_paths"}}
            for i in range(1, 5)
        },
    }
    assert len(build_model(document, max_rows=80).links.relation("pair_names_a").targets) == 80
    with pytest.raises(Refused, match="routing domains of link ends would build 80 rows") as refused:
        build_model(document, max_rows=79)
    assert refused.value.refusals[0].rule == "too-large"


def test_question_failure_studies_form_a_relation() -> None:
    document: dict[str, object] = {
        "network": {
            "nodes": {"a": {}, "b": {}},
            "links": {"w": {"ends": ["a", "b"], "capacity": 1}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "failures": {"pool": {"count": 20, "links": "w", "any": 1}},
        "questions": {"q": {"count": 10, "type": "placement", "demands": "d", "failures": "pool"}},
    }
    assert len(build_model(document, max_rows=200).questions) == 10
    with pytest.raises(Refused, match="questions failures would build 200 rows") as refused:
        build_model(document, max_rows=199)
    assert refused.value.refusals[0].rule == "too-large"
