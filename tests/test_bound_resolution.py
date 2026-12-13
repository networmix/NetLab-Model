"""Compare bound records with the same rows written as literal records."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from inspect import currentframe
from itertools import product
from statistics import median
from time import perf_counter
from typing import cast

import numpy as np
import pytest

from netlab_model import Index, Model, Refused, Table, _evaluation, build_model
from netlab_model._columns import Ints
from netlab_model._records import Entry
from netlab_model._statements import Bound


def test_one_binding_for_a_course_at_every_size(monkeypatch: pytest.MonkeyPatch) -> None:
    emitted = 0
    original = _evaluation.matches

    def counted(
        tables: Mapping[str, Table],
        kind: str,
        selection: Entry,
        initial: Bound,
    ) -> Iterator[tuple[Ints, Bound]]:
        nonlocal emitted
        for rows, binding in original(tables, kind, selection, initial):
            emitted += 1
            assert emitted == 1
            yield rows, binding

    monkeypatch.setattr(_evaluation, "matches", counted)
    medians: list[float] = []
    for size in (8, 32, 64, 128):
        jacks = [f"{'pq'[i % 2]}[1]/jack[{i + 1}]" for i in range(size + 1)]
        segments = {f"f{i}": {"ends": [jacks[i], jacks[i + 1]]} for i in range(size)}
        holder = {"count": 1, "physical": {"jack": {"count": size + 1}}}
        data = {
            "physical": {"p": holder, "q": holder, **segments, "route": {"segments": list(segments)}},
            "rules": [
                {
                    "physical": "route",
                    "match": {"segments.ends": ["p[$i]", "q[$i]"]},
                    "set": {"attrs.hit": True},
                }
            ],
        }
        elapsed: list[float] = []
        for _ in range(1 if size == 8 else 3):
            emitted = 0
            start = perf_counter()
            model = build_model(data)
            elapsed.append(perf_counter() - start)
            assert emitted == 1
            assert model.physical.column("attrs.hit").decode(model.physical.rows(["route"])) == [True]
        if size != 8:
            medians.append(median(elapsed))
    assert medians[2] <= 3.5 * medians[1] and medians[2] <= 7.5 * medians[0], medians


@pytest.mark.parametrize("course", [False, True])
def test_rule_captures_a_shared_index_from_physical_ends(course: bool) -> None:
    fibre: dict[str, object] = {"ends": ["p[2]", "q[2]"]}
    route: dict[str, object] = {"segments": ["fibre"]} if course else fibre
    model = build_model(
        {
            "physical": {"p": {"count": 2}, "q": {"count": 2}, "fibre": fibre, "route": route},
            "rules": [
                {
                    "physical": "route",
                    "match": {"ends": ["p[$index]", "q[$index]"]},
                    "set": {"attrs.matched": True},
                }
            ],
        }
    )
    (row,) = model.physical.rows(["route"])
    assert model.physical.column("attrs.matched").value_at(int(row)) is True


def _wires(
    document: Mapping[str, object], libraries: Sequence[Mapping[str, object]] = ()
) -> tuple[str, ...] | set[str]:
    try:
        model = build_model(document, libraries)
    except Refused as error:
        return {item.rule for item in error.refusals}
    return tuple(model.links.identity(row) for row in range(len(model.links)))


@pytest.mark.parametrize("widths", [(1, 3), (2, 1, 3), (3, 3)])
@pytest.mark.parametrize("missing", [False, True], ids=["within-width", "past-width"])
@pytest.mark.parametrize("wildcard", [False, True], ids=["two-indices", "wildcard"])
def test_generated_link_ends_agree_with_literal_rows(
    widths: tuple[int, ...], missing: bool, wildcard: bool
) -> None:
    nodes: dict[str, object] = {"spare": {}, "z": {}}
    if wildcard:
        nodes.update({f"s{i}": {"nodes": {"p": {"count": width}}} for i, width in enumerate(widths)})
        template = "*/p[{k}]"
        size = max(widths) + int(missing)
    else:
        nodes["site"] = {"count": len(widths)}
        for i, width in enumerate(widths, start=1):
            nodes[f"site[{i}]"] = {"nodes": {"p": {"count": i + width - 1}}}
        template = "site[{k}]/p[{k}]"
        size = len(widths) + int(missing)

    def ends(k: int | str) -> object:
        return [[template.format(k=k), "spare"], "z"]

    bound = {
        "w": {"expand": {"vars": [{"k": list(range(1, (size) + 1))}]}, "ends": ends("$k"), "capacity": 10}
    }
    written: dict[str, object] = {"w": {"count": size}}
    for row in range(1, size + 1):
        written[f"w[{row}]"] = {"ends": ends(row), "capacity": 10}

    direct = {"nodes": nodes, "links": bound}
    literal = {"nodes": nodes, "links": written}
    expected = _wires({"network": literal})
    assert _wires({"network": direct}) == expected
    if missing and not wildcard:
        assert expected == {"name-does-not-resolve"}
    else:
        assert isinstance(expected, tuple)
        origins = sum(widths) if wildcard else len(widths)
        assert len(expected) == origins + size

    model = {"network": {"nodes": {"holder": {"blueprint": "B"}}}}
    expected_held = _wires({"network": {"nodes": {"holder": literal}}})
    library = {"blueprints": {"B": direct}}
    assert _wires(model, (library,)) == expected_held
    assert _wires({**model, **library}) == expected_held


def _members(model: Model, section: str, field: str) -> list[tuple[str, ...]]:
    table = model.tables()[section]
    relation = table.relation(field)
    return [
        tuple(model.nodes.address(relation.targets[relation.offsets[i] : relation.offsets[i + 1]]))
        for i in range(len(table))
    ]


@pytest.mark.parametrize(("group_size", "racks", "spines"), [(1, 4, 3), (2, 6, 2), (3, 12, 1)])
def test_fresh_end_variable_pairs_within_one_declared_member(
    group_size: int, racks: int, spines: int
) -> None:
    nodes = {"r": {"count": racks}, "s": {"count": spines}}
    ends = [f"r[group $q of size {group_size}]", "s[$q]"]
    expected = {
        f"w (r[{rack}], s[{(rack - 1) // group_size + 1}])" for rack in range(1, group_size * spines + 1)
    }
    model = build_model({"network": {"nodes": nodes, "links": {"w": {"ends": ends, "capacity": 10}}}})
    assert model.links.address(range(len(model.links))) == ["w"] * len(expected)
    assert {model.links.identity(row) for row in range(len(model.links))} == expected

    declared = {"ends": ends, "capacity": 10, "expand": {"vars": [{"q": list(range(1, spines + 2))}]}}
    with pytest.raises(Refused) as error:
        build_model({"network": {"nodes": nodes, "links": {"w": declared}}})
    assert [issue.rule for issue in error.value.refusals] == ["name-does-not-resolve"]


@pytest.mark.parametrize("width", [2, 4, 7])
def test_generated_rule_rows_unite_domain_members(width: int) -> None:
    base: dict[str, object] = {
        "network": {"nodes": {"site": {"count": width, "nodes": {"leaf": {}}}}},
        "domains": {"D": {"transit": False}},
    }
    numbers = list(range(1, width + 1))
    expanded = {"expand": {"vars": [{"i": numbers}]}, "domains": "D", "set": {"nodes": "site[$i]"}}
    written = [{"domains": "D", "set": {"nodes": f"site[{i}]"}} for i in reversed(numbers)]
    expected = [tuple(f"site[{i}]" for i in numbers)]
    for rules in ([expanded], written):
        assert _members(build_model({**base, "rules": rules}), "domains", "nodes") == expected


@pytest.mark.parametrize("width", [2, 7, 19])
def test_counted_demand_lookup_matches_general_lookup_and_literal_rows(width: int) -> None:
    base = {"network": {"nodes": {"a": {"count": width}, "b": {}}}}
    common = {"destination": "b", "rate": 1}
    batched = {"w": {**common, "count": width}, "w[$k]": {"source": "a[$k]"}}
    general = {"w": {**common, "expand": {"vars": [{"k": list(range(1, width + 1))}]}, "source": "a[$k]"}}
    written: dict[str, object] = {"w": {**common, "count": width}}
    written.update({f"w[{row}]": {"source": f"a[{row}]"} for row in range(1, width + 1)})
    expected = [(f"a[{row}]",) for row in range(1, width + 1)]
    for demands in (batched, general, written):
        assert _members(build_model({**base, "demands": demands}), "demands", "source") == expected


@pytest.mark.parametrize("width", [2, 4])
@pytest.mark.parametrize(
    ("section", "field", "other"),
    [
        ("demands", "source", {"destination": "z", "rate": 1}),
        ("demands", "destination", {"source": "z", "rate": 1}),
        ("domains", "nodes", {}),
        ("failures", "nodes", {"any": "all"}),
    ],
)
def test_generated_nested_reference_conditions_agree_with_literal_rows(
    width: int, section: str, field: str, other: dict[str, object]
) -> None:
    nodes: dict[str, object] = {"z": {}}
    numbers = list(range(1, width + 1))
    for row in numbers:
        nodes[f"a{row}"] = {"location": f"room[{row}]", "attrs.router": True}
        nodes[f"b{row}"] = {"location": f"room[{row}]", "attrs.router": False}
    base = {"physical": {"room": {"count": width}}, "network": {"nodes": nodes}}

    def selection(k: int | str) -> object:
        return {"nodes": {"nodes": "*", "match": {"location": f"room[{k}]"}}, "match": {"attrs.router": True}}

    bound = {"w": {**other, "expand": {"vars": [{"k": numbers}]}, field: selection("$k")}}
    written: dict[str, object] = {"w": {**other, "expand": {"vars": [{"k": numbers}]}}}
    written.update({f"w[{row}]": {field: selection(row)} for row in numbers})
    expected = [(f"a{row}",) for row in numbers]
    assert _members(build_model({**base, section: bound}), section, field) == expected
    assert _members(build_model({**base, section: written}), section, field) == expected


@pytest.mark.parametrize("width", [2, 5])
def test_generated_counted_rule_capture_agrees_with_expanded_rules(width: int) -> None:
    base = {"physical": {"room": {"count": width}}, "network": {"nodes": {"r": {"count": width}}}}
    captured = {"nodes": "r[$k]", "set": {"location": "room[$k]"}}
    expanded = [{"nodes": f"r[{row}]", "set": {"location": f"room[{row}]"}} for row in range(1, width + 1)]
    expected = [f"room[{row}]" for row in range(1, width + 1)]
    for rules in ([captured], expanded):
        model = build_model({**base, "rules": rules})
        assert model.nodes.column("location").decode(range(width)) == expected


@pytest.mark.parametrize("form", ["index", "group", "position"])
@pytest.mark.parametrize(
    ("before", "after"),
    [
        (("i",), ()),
        ((), ("i",)),
        (("i", "j"), ()),
        ((), ("i", "j")),
        (("i",), ("j",)),
    ],
)
def test_declared_coordinates_with_a_fresh_shared_end_variable(
    form: str, before: tuple[str, ...], after: tuple[str, ...]
) -> None:
    axes = before + after

    def nested(path: tuple[str, ...], children: dict[str, object]) -> dict[str, object]:
        for name in reversed(path):
            children = {f"tier-{name}": {"count": 2, "nodes": children}}
        return children

    nodes = nested(
        before,
        {
            "rack": {"count": 4, **({"nodes": nested(after, {})} if after else {})},
            "spine": {"count": 2, **({"nodes": nested(after, {})} if after else {})},
        },
    )

    # A trailing tier is itself a counted leaf; any preceding tier holds it.
    def path(steps: tuple[str, ...], row: Mapping[str, str | int]) -> list[str]:
        return [f"tier-{name}[{row[name]}]" for name in steps]

    def operand(name: str, index: str | int, row: Mapping[str, str | int]) -> str:
        return "/".join([*path(before, row), f"{name}[{index}]", *path(after, row)])

    def ends(row: Mapping[str, str | int]) -> list[str]:
        term = {"index": "$q", "group": "group $q of size 2", "position": "position $q in cycles of 2"}[form]
        return [operand("rack", term, row), operand("spine", "$q", row)]

    expansion = {"vars": [{axis: [1, 2]} for axis in axes]}
    bound = {"w": {"expand": expansion, "ends": ends({name: f"${name}" for name in axes}), "capacity": 10}}
    written: dict[str, object] = {"w": {"expand": expansion}}
    expected: set[str] = set()
    for numbers in product((1, 2), repeat=len(axes)):
        member = "w" + "".join(f"[{number}]" for number in numbers)
        row = dict(zip(axes, numbers, strict=True))
        written[member] = {"ends": ends(row), "capacity": 10}
        for rack in range(1, 3 if form == "index" else 5):
            spine = {"index": rack, "group": (rack - 1) // 2 + 1, "position": (rack - 1) % 2 + 1}[form]
            expected.add(f"{member} ({operand('rack', rack, row)}, {operand('spine', spine, row)})")

    body = {"nodes": nodes, "links": bound}
    explicit = {"nodes": nodes, "links": written}
    literal = _wires({"network": explicit})
    assert isinstance(literal, tuple)
    assert set(literal) == expected
    assert _wires({"network": body}) == literal

    model = {"network": {"nodes": {"holder": {"blueprint": "B"}}}}
    expected_held = _wires({"network": {"nodes": {"holder": explicit}}})
    library = {"blueprints": {"B": body}}
    assert _wires(model, (library,)) == expected_held
    assert _wires({**model, **library}) == expected_held


@pytest.mark.parametrize("receiver", ["links", "demands", "domains", "failures"])
@pytest.mark.parametrize("missing", ["name", "index", "threshold"])
@pytest.mark.parametrize("nested", [False, True], ids=["match", "nested-match"])
def test_unbound_operand_beside_a_declared_condition_value(receiver: str, missing: str, nested: bool) -> None:
    if missing == "threshold":
        columns: dict[str, object] = {"i": [1]}
        match: dict[str, object] = {"location": "p[$i]", "attrs.level": {">=": "$minimum"}}
        key = ">="
    else:
        columns = {"i": [1]} if missing == "name" else {"place": ["p"]}
        match = {"location": "$place[$i]"}
        key = "location"
    selection: dict[str, object] = {"nodes": "a", "match": match}
    if nested:
        selection = {"nodes": selection, "match": {"attrs.ok": True}}
    body: dict[str, object] = {"expand": {"vars": [{name: column} for name, column in columns.items()]}}
    network: dict[str, object] = {"nodes": {"a": {"location": "p[1]", "attrs.ok": True}, "z": {}}}
    document: dict[str, object] = {"physical": {"p": {"count": 1}}, "network": network}
    if receiver == "links":
        body["ends"] = [selection, "z"]
        network["links"] = {"w": body}
    else:
        if receiver == "demands":
            body.update(source=selection, destination="z", rate=1)
        else:
            body["nodes"] = selection
            if receiver == "failures":
                body["any"] = "all"
        document[receiver] = {"w": body}

    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "unbound-variable"
    assert issue.places[0].key_path[-1] == key


@pytest.mark.parametrize("blueprint", [False, True], ids=["inline", "blueprint"])
def test_local_link_holder_ranges_grow_in_proportion_to_sites(
    monkeypatch: pytest.MonkeyPatch, blueprint: bool
) -> None:
    arange = cast(Callable[..., Ints], np.arange)  # pyright: ignore[reportUnknownMemberType]
    allocated = 0

    def counted_arange(*args: object, **kwargs: object) -> Ints:
        nonlocal allocated
        rows = arange(*args, **kwargs)
        frame = currentframe()
        if frame is not None and frame.f_back is not None and frame.f_back.f_code.co_name == "_bound_ends":
            allocated += len(rows)
        return rows

    monkeypatch.setattr(np, "arange", counted_arange)
    body = {
        "nodes": {"p": {"count": 2}, "sw": {}},
        "links": {"w": {"expand": {"vars": [{"k": [1, 2]}]}, "ends": ["p[$k]", "sw"], "capacity": 10}},
    }
    work_per_site: list[float] = []
    for size in (8, 32, 128):
        doc: dict[str, object] = {"network": {"nodes": {"site": {"count": size, **body}}}}
        if blueprint:
            doc = {
                "network": {"nodes": {"site": {"count": size, "blueprint": "B"}}},
                "blueprints": {"B": body},
            }
        allocated = 0
        model = build_model(doc)
        assert len(model.links) == size * 2
        assert allocated <= size
        work_per_site.append(allocated / size)
    assert work_per_site[0] == work_per_site[1] == work_per_site[2]


def test_known_rule_step_keeps_its_name_while_an_index_is_captured() -> None:
    base = {
        "physical": {"p": {"count": 2}},
        "network": {"nodes": {"7": {"count": 2}, "07": {"count": 2}}},
    }
    rule = {"nodes": "$family[$i]", "set": {"location": "p[$i]"}}
    literal = {"nodes": "7[$i]", "set": rule["set"]}
    expected = build_model({**base, "rules": [literal]}).nodes.column("location").decode(range(4))
    model = build_model({**base, "rules": [{**rule, "expand": {"vars": [{"family": ["7"]}]}}]})
    assert model.nodes.column("location").decode(range(4)) == expected
    assert model.nodes.column("location").decode(model.nodes.rows(["7"])) == ["p[1]", "p[2]"]

    with pytest.raises(Refused) as error:
        build_model({**base, "rules": [{**rule, "expand": {"vars": [{"family": [7]}]}}]})
    assert [issue.rule for issue in error.value.refusals] == ["binding-not-allowed"]


@pytest.mark.parametrize("width", [2, 4])
@pytest.mark.parametrize("bound_scope", [False, True], ids=["family-scope", "member-scope"])
def test_question_condition_agrees_with_literal_demand_selections(width: int, bound_scope: bool) -> None:
    base = {
        "network": {"nodes": {"r": {"count": width}, "z": {}}},
        "demands": {
            "flow": {
                "expand": {"vars": [{"i": list(range(1, (width) + 1))}]},
                "source": "r[$i]",
                "destination": "z",
                "rate": 1,
            }
        },
    }

    def selection(k: int | str) -> dict[str, object]:
        return {"demands": f"flow[{k}]" if bound_scope else "flow", "match": {"source": f"r[{k}]"}}

    family = {"count": width, "type": "placement"}
    bound = {"q": family, "q[$k]": {"demands": selection("$k")}}
    written: dict[str, object] = {"q": family}
    written.update({f"q[{k}]": {"demands": selection(k)} for k in range(1, width + 1)})
    expected = [[f"flow[{k}]"] for k in range(1, width + 1)]
    for questions in (bound, written):
        model = build_model({**base, "questions": questions})
        demands = model.questions.relation("demands")
        assert [model.demands.address(demands.targets_at(i)) for i in range(width)] == expected


@pytest.mark.parametrize("size", [2, 3, 4])
def test_end_list_captures_from_each_rows_named_families(size: int) -> None:
    west = ["west-a", "west-b"]
    east = ["east-a", "east-b"]
    nodes = {name: {"count": 2 * size} for name in west + east}
    nodes["sw"] = {"count": 2}

    def ends(consecutive: str, alternating: str) -> list[object]:
        return [
            [f"{consecutive}[group $q of size {size}]", f"{alternating}[position $q in cycles of 2]"],
            "sw[$q]",
        ]

    family = {"expand": {"mode": "zip", "vars": [{"west": west}, {"east": east}]}}
    bound = {"w": {**family, "ends": ends("$west", "$east"), "capacity": 10}}
    written: dict[str, object] = {"w": family}
    expected: set[str] = set()
    for a, b in zip(west, east, strict=True):
        member = f"w[{a}][{b}]"
        written[member] = {"ends": ends(a, b), "capacity": 10}
        for rack in range(1, 2 * size + 1):
            expected.add(f"{member} (sw[{(rack - 1) // size + 1}], {a}[{rack}])")
            expected.add(f"{member} ({b}[{rack}], sw[{(rack - 1) % 2 + 1}])")

    for links in (bound, written):
        model = build_model({"network": {"nodes": nodes, "links": links}})
        actual = [model.links.identity(row) for row in range(len(model.links))]
        assert len(actual) == len(expected)
        assert set(actual) == expected


def test_end_list_captures_only_candidates_that_passed_each_items_filter() -> None:
    nodes: dict[str, object] = {"r": {"count": 4}, "sw": {"count": 2}}
    for rack in range(1, 5):
        nodes[f"r[{rack}]"] = {"attrs.grouped": rack <= 2}
    end = {
        "nodes": [
            {"nodes": "$a[group $q of size 2]", "match": {"attrs.grouped": True}},
            {"nodes": "$b[position $q in cycles of 2]", "match": {"attrs.grouped": False}},
        ]
    }
    link = {"expand": {"vars": [{"a": ["r"]}, {"b": ["r"]}]}, "ends": [end, "sw[$q]"], "capacity": 10}
    model = build_model({"network": {"nodes": nodes, "links": {"w": link}}})
    assert [model.links.identity(row) for row in range(len(model.links))] == [
        f"w[r][r] (r[{rack}], sw[{spine}])" for rack, spine in enumerate((1, 1, 1, 2), start=1)
    ]


def test_rule_match_capture_must_have_another_use() -> None:
    base = {
        "physical": {"p": {"count": 2}},
        "network": {"nodes": {"r": {"count": 2}}},
        "domains": {"d": {"count": 2}, "d[1]": {"nodes": "r[1]"}, "d[2]": {"nodes": "r[2]"}},
    }
    selected = {"domains": "d", "expand": {"vars": [{"family": ["r"]}]}, "match": {"nodes": "$family[$i]"}}
    with pytest.raises(Refused) as error:
        build_model({**base, "rules": [{**selected, "set": {"attrs.tag": "tagged"}}]})
    (issue,) = error.value.refusals
    assert issue.rule == "unbound-variable" and issue.places[0].key_path[-2:] == ("match", "nodes")

    model = build_model({**base, "rules": [{**selected, "set": {"physical": "p[$i]"}}]})
    physical = model.domains.relation("physical")
    assert [model.physical.address(physical.targets_at(i)) for i in range(2)] == [["p[1]"], ["p[2]"]]


@pytest.mark.parametrize("bound", [False, True], ids=["unbound", "bound"])
def test_link_end_checks_condition_bindings_even_when_its_scope_is_empty(bound: bool) -> None:
    absent = {"nodes": "a", "match": {"attrs.i": 8}}
    end = {"nodes": absent, "match": {"attrs.i": "$k"}}
    link: dict[str, object] = {"ends": [[end, "b"], "z"], "capacity": 10}
    doc = {"network": {"nodes": {"a": {"attrs.i": 1}, "b": {}, "z": {}}, "links": {"w": link}}}
    if bound:
        link["expand"] = {"vars": [{"k": [1, 2]}]}
        model = build_model(doc)
        assert [model.links.identity(row) for row in range(len(model.links))] == [
            "w[1] (b, z)",
            "w[2] (b, z)",
        ]
    else:
        with pytest.raises(Refused) as error:
            build_model(doc)
        (issue,) = error.value.refusals
        assert issue.rule == "unbound-variable" and issue.places[0].key_path[-2:] == ("match", "attrs.i")


def test_question_unites_an_empty_bound_demand_slice_with_its_baseline() -> None:
    document: dict[str, object] = {
        "network": {"nodes": {"a": {}, "b": {}, "z": {}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {
            "flow": {
                "expand": {"mode": "zip", "vars": [{"u": ["n", "s"]}, {"v": ["x", "y"]}]},
                "source": "a",
                "destination": "z",
                "rate": 2,
            },
            "baseline": {"source": "b", "destination": "z", "rate": 1},
        },
        "questions": {
            "q": {
                "expand": {"mode": "zip", "vars": [{"u": ["n", "s"]}, {"minimum": [1, 2]}]},
                "type": "placement",
                "demands": [
                    {"demands": "flow[$u][x]", "match": {"rate": {">=": "$minimum"}}},
                    "baseline",
                ],
            }
        },
    }
    model = build_model(document)
    demands = model.questions.relation("demands")
    assert [model.demands.address(demands.targets_at(i)) for i in range(2)] == [
        ["baseline", "flow[n][x]"],
        ["baseline"],
    ]


@pytest.mark.parametrize("receiver", ["links", "demands", "domains", "failures", "questions", "rules"])
@pytest.mark.parametrize(
    ("value", "word"), [("high", "type"), (7, "binding-not-allowed")], ids=["threshold", "name"]
)
def test_bound_operand_has_its_type_checked_before_empty_selection(
    receiver: str, value: str | int, word: str
) -> None:
    network: dict[str, object] = {"nodes": {"a": {"location": "p"}, "b": {}, "z": {}}}
    document: dict[str, object] = {"network": network, "physical": {"p": {}}}
    body: dict[str, object] = {"expand": {"vars": [{"bad": [value]}]}}
    kind = "demands" if receiver == "questions" else "nodes"
    absent = {kind: "flow" if kind == "demands" else "a", "match": {"attrs.tier": 42}}
    if value == "high":
        match: dict[str, object] = {"attrs.tier": {">=": "$bad"}}
    else:
        match = {"source" if kind == "demands" else "location": "$bad"}
    selected = {kind: absent, "match": match}
    if receiver == "links":
        body["ends"] = [[selected, "b"], "z"]
        network["links"] = {"w": body}
    elif receiver == "demands":
        body.update(source=[selected, "b"], destination="z", rate=1)
        document["demands"] = {"w": body}
    elif receiver == "questions":
        document["demands"] = {"flow": {"source": "a", "destination": "z", "rate": 1}}
        document["questions"] = {"w": {**body, "type": "placement", "demands": [selected, "flow"]}}
    elif receiver == "rules":
        document["rules"] = [{**body, **selected, "set": {"attrs.tag": "marked"}}]
    else:
        body["nodes"] = [selected, "b"]
        if receiver == "failures":
            body["any"] = "all"
        document[receiver] = {"w": body}

    with pytest.raises(Refused) as error:
        build_model(document)
    assert [issue.rule for issue in error.value.refusals] == [word]


@pytest.mark.parametrize("indexed", [False, True], ids=["name", "indexed-name"])
def test_unordered_end_condition_needs_a_supplier_for_a_name(indexed: bool) -> None:
    suffix = "[1]" if indexed else ""
    family: dict[str, object] = {"count": 1} if indexed else {}
    document: dict[str, object] = {
        "network": {
            "nodes": {"a": family, "b": family, "z": {}},
            "links": {
                "a-z": {"ends": [f"a{suffix}", "z"], "capacity": 10},
                "b-z": {"ends": [f"b{suffix}", "z"], "capacity": 10},
            },
        }
    }
    rule = {"links": "*", "match": {"ends": [f"$family{suffix}", "z"]}, "set": {"metric": 9}}
    with pytest.raises(Refused) as error:
        build_model({**document, "rules": [rule]})
    (issue,) = error.value.refusals
    assert issue.rule == "unbound-variable"
    assert issue.places[0].key_path[-3:] == ("match", "ends", Index(0))

    model = build_model({**document, "rules": [{**rule, "expand": {"vars": [{"family": ["a"]}]}}]})
    metric = model.links.column("metric")
    assert metric.decode(model.links.rows(["a-z"])) == [9]
    assert metric.decode(model.links.rows(["b-z"])) != [9]


@pytest.mark.parametrize("pattern", [False, True], ids=["ordinary", "one-to-one"])
@pytest.mark.parametrize(
    "right_ports", [(("lo", 2), ("hi", 1)), (("lo", 1), ("lo", 2)), (("lo", 1), ("hi", 2))]
)
def test_generated_pairs_keep_every_shared_index_and_refuse_a_positional_pattern(
    pattern: bool, right_ports: tuple[tuple[str, int], ...]
) -> None:
    left_ports = (("lo", 1), ("hi", 2))
    sites = (1, 2)
    children: dict[str, object] = {}
    for side, chosen in (("p", left_ports), ("q", right_ports)):
        children[side] = {"expand": {"vars": [{"lane": ["lo", "hi"]}, {"port": [1, 2]}]}}
        children.update({f"{side}[{lane}][{port}]": {"attrs.chosen": True} for lane, port in chosen})
    link: dict[str, object] = {
        "expand": {"vars": [{"s": list(sites)}]},
        "capacity": 10,
        "ends": [
            {"nodes": f"site[$s]/{side}[$lane][$port]", "match": {"attrs.chosen": True}}
            for side in ("p", "q")
        ],
    }
    if pattern:
        link["pattern"] = "one_to_one"
    doc = {"network": {"nodes": {"site": {"count": len(sites), "nodes": children}}, "links": {"w": link}}}
    if pattern:
        with pytest.raises(Refused) as error:
            build_model(doc)
        (issue,) = error.value.refusals
        assert issue.rule == "unknown-key" and issue.places[0].key_path[-1] == "pattern"
        assert issue.message == "link 'w': undeclared field 'pattern'"
        return

    shared = set(left_ports) & set(right_ports)
    if not shared:
        with pytest.raises(Refused) as error:
            build_model(doc)
        assert [issue.rule for issue in error.value.refusals] == ["link-has-no-pair"]
        return

    model = build_model(doc)
    expected = {
        f"w[{site}] (site[{site}]/p[{lane}][{port}], site[{site}]/q[{lane}][{port}])"
        for site in sites
        for lane, port in shared
    }
    actual = [model.links.identity(i) for i in range(len(model.links))]
    assert len(actual) == len(expected)
    assert set(actual) == expected


def _fallback_end_document(
    match: Mapping[str, object], columns: Mapping[str, list[int] | list[str]], *, scope_matches: bool
) -> dict[str, object]:
    end = {"nodes": {"nodes": "a", "match": {"attrs.tier": 1 if scope_matches else 42}}, "match": match}
    link: dict[str, object] = {"ends": [[end, "b"], "z"], "capacity": 10}
    if columns:
        link["expand"] = {"vars": [{name: column} for name, column in columns.items()]}
    return {
        "physical": {"p": {"count": 2}},
        "network": {
            "nodes": {"a": {"location": "p[1]", "attrs.tier": 1, "attrs.tags": ["red"]}, "b": {}, "z": {}},
            "links": {"w": link},
        },
    }


@pytest.mark.parametrize("coordinate", [1, 3])
@pytest.mark.parametrize("bound", [False, True], ids=["literal", "bound"])
@pytest.mark.parametrize("scope_matches", [False, True], ids=["empty-scope", "populated-scope"])
def test_reference_operand_is_resolved_before_the_candidate_scope(
    coordinate: int, bound: bool, scope_matches: bool
) -> None:
    match = {"location": "p[$i]" if bound else f"p[{coordinate}]"}
    doc = _fallback_end_document(match, {"i": [coordinate]} if bound else {}, scope_matches=scope_matches)
    if coordinate == 3:
        with pytest.raises(Refused) as error:
            build_model(doc)
        (refusal,) = error.value.refusals
        assert refusal.rule == "name-does-not-resolve"
        assert refusal.places[0].key_path[-2:] == ("match", "location")
        return

    model = build_model(doc)
    member = "w[1]" if bound else "w"
    expected = [f"{member} (a, z)", f"{member} (b, z)"] if scope_matches else [f"{member} (b, z)"]
    assert [model.links.identity(row) for row in range(len(model.links))] == expected


def test_reference_operand_allows_coordinates_without_a_joint_member() -> None:
    doc: dict[str, object] = {
        "physical": {"p": {"expand": {"mode": "zip", "vars": [{"site": ["n", "s"]}, {"port": ["x", "y"]}]}}},
        "network": {
            "nodes": {"a": {"location": "p[n][x]"}, "b": {}, "z": {}},
            "links": {
                "w": {
                    "expand": {"vars": [{"site": ["n"]}]},
                    "ends": [[{"nodes": "a", "match": {"location": "p[$site][y]"}}, "b"], "z"],
                    "capacity": 10,
                }
            },
        },
    }
    model = build_model(doc)
    assert [model.links.identity(row) for row in range(len(model.links))] == ["w[n] (b, z)"]


@pytest.mark.parametrize("receiver", ["location", "attrs.tags"])
@pytest.mark.parametrize("scope_matches", [False, True], ids=["empty-scope", "populated-scope"])
def test_contains_uses_declared_multiplicity_or_a_free_tags_value(receiver: str, scope_matches: bool) -> None:
    doc = _fallback_end_document(
        {receiver: {"contains": "$needle"}}, {"needle": ["red"]}, scope_matches=scope_matches
    )
    if receiver == "location":
        with pytest.raises(Refused) as error:
            build_model(doc)
        assert [issue.rule for issue in error.value.refusals] == ["invalid-condition"]
        return
    model = build_model(doc)
    expected = ["w[red] (a, z)", "w[red] (b, z)"] if scope_matches else ["w[red] (b, z)"]
    assert [model.links.identity(row) for row in range(len(model.links))] == expected


def test_contains_on_a_questions_rate_refuses_before_its_empty_scope() -> None:
    doc: dict[str, object] = {
        "network": {"nodes": {"a": {}, "z": {}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"flow": {"source": "a", "destination": "z", "rate": 1}},
        "questions": {
            "q": {
                "type": "placement",
                "demands": [
                    {
                        "demands": {"demands": "flow", "match": {"attrs.tier": 42}},
                        "match": {"rate": {"contains": 1}},
                    },
                    "flow",
                ],
            }
        },
    }
    with pytest.raises(Refused) as error:
        build_model(doc)
    assert [issue.rule for issue in error.value.refusals] == ["invalid-condition"]


@pytest.mark.parametrize("second_tier", [1, 2])
def test_repeated_match_path_keeps_typed_references_and_requires_agreement(second_tier: int) -> None:
    repeated: dict[str, object] = {"attrs.tier": 1, "attrs": {"tier": second_tier}}
    bad = _fallback_end_document(
        {**repeated, "location": "$place[$typo]"}, {"place": ["p"]}, scope_matches=False
    )
    with pytest.raises(Refused) as error:
        build_model(bad)
    (issue,) = error.value.refusals
    if second_tier == 2:
        assert issue.rule == "stated-twice" and issue.places[0].key_path[-3:] == ("match", "attrs", "tier")
    else:
        assert issue.rule == "unbound-variable" and issue.places[0].key_path[-1] == "location"

    good = _fallback_end_document({**repeated, "location": "$place[1]"}, {"place": ["p"]}, scope_matches=True)
    if second_tier == 2:
        with pytest.raises(Refused) as error:
            build_model(good)
        assert [issue.rule for issue in error.value.refusals] == ["stated-twice"]
        return
    model = build_model(good)
    assert [model.links.identity(row) for row in range(len(model.links))] == ["w[p] (a, z)", "w[p] (b, z)"]


@pytest.mark.parametrize("value", [1, 2])
def test_repeated_match_path_checks_the_substituted_value_before_an_empty_scope(value: int) -> None:
    doc = _fallback_end_document(
        {"attrs.tier": "$wanted", "attrs": {"tier": 1}}, {"wanted": [value]}, scope_matches=False
    )
    if value == 2:
        with pytest.raises(Refused) as error:
            build_model(doc)
        (issue,) = error.value.refusals
        assert issue.rule == "stated-twice" and issue.places[0].key_path[-3:] == ("match", "attrs", "tier")
        return
    model = build_model(doc)
    assert [model.links.identity(row) for row in range(len(model.links))] == ["w[1] (b, z)"]
