"""Check generated physical reads, exact arithmetic and whole-read growth."""

from __future__ import annotations

import gc
from fractions import Fraction
from pathlib import Path
from statistics import median
from time import thread_time_ns
from unittest.mock import patch

import pytest
import yaml

from netlab_model import Index, Refused, _assembly, build_model, read_model, select
from workloads.physical import Mode, document, verify


@pytest.mark.parametrize("size", [None, 8], ids=["three-levels", "children"])
def test_physical_relation_levels_prepare_generic_tables_once(tmp_path: Path, size: int | None) -> None:
    records: dict[str, object]
    if size is None:
        records = {
            "physical": {
                "a": {},
                "b": {},
                "span": {"ends": ["a", "b"], "length": 7},
                "route": {
                    "ends": ["a", "b"],
                    "segments": ["span"],
                    "physical": {"port": {"ends": ["/a", "/b"]}},
                },
            },
            "network": {"nodes": {"device": {}}},
            "rules": [{"nodes": "device", "set": {"attrs.seen": True}}],
        }
    else:
        records = document("children", size)
    path = tmp_path / "model.yaml"
    path.write_text(yaml.safe_dump(records), encoding="utf-8")
    with (
        patch.object(_assembly, "generic_tables", wraps=_assembly.generic_tables) as prepared,
        patch.object(_assembly, "physical_ends", wraps=_assembly.physical_ends) as ends,
    ):
        model = read_model(path)
    if size is None:
        physical = model.physical
        assert physical.effective("ends").value.decode(physical.rows(["route/port"])) == [("a", "b")]
        assert physical.effective("length").value.decode(physical.rows(["route"])) == [7]
        assert model.nodes.column("attrs.seen").decode(model.nodes.rows(["device"])) == [True]
    else:
        verify(model, "children", size)
    assert ends.call_count == 1  # All levels share the same operand slots.
    assert prepared.call_count == 1


@pytest.mark.parametrize(
    ("carrier", "rule", "fragment"),
    [
        ("x/lane[1]", "end-outside-carrier", "x/lane[1]"),
        ("x/lane", "names-two", "Name the specific carrier"),
    ],
)
def test_circuit_keys_name_one_carrier_with_matching_ends(carrier: str, rule: str, fragment: str) -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "physical": {
                    "pa": {},
                    "pb": {},
                    "pc": {},
                    "x": {"ends": ["pa", "pc"], "physical": {"lane": {"count": 2}}},
                },
                "network": {
                    "nodes": {"a": {"location": "pa"}, "b": {"location": "pb"}},
                    "links": {"l": {"ends": ["a", "b"], "capacity": 10, "via": {carrier: 1}}},
                },
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == rule
    assert fragment in issue.message
    assert issue.places[0].key_path == ("network", "links", "l", "via", carrier)


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("coordinate", ["u", "v"])
def test_bound_circuit_key_cardinality_is_judged_on_the_selected_member(held: bool, coordinate: str) -> None:
    wire = {"ends": ["a", "b"], "capacity": 10, "via": {"$way/lane": 2}}
    shape = {"expand": {"vars": [{"way": [coordinate]}]}}
    link = {**shape, "ends": ["a", "b"], "links": {"wire": wire}} if held else {**shape, **wire}
    data = {
        "physical": {
            "p": {},
            "q": {},
            "u": {"ends": ["p", "q"], "physical": {"lane": {"count": 1}}},
            "v": {"ends": ["p", "q"], "physical": {"lane": {"count": 2}}},
        },
        "network": {"nodes": {"a": {}, "b": {"location": "q"}}, "links": {"w": link}},
        "rules": [
            {
                "nodes": "a",
                "expand": {"vars": [{"c": {"links": f"w[{coordinate}]", "group_by": "capacity"}}]},
                "set": {"location": "p"},
            }
        ],
    }
    if coordinate == "v":
        with pytest.raises(Refused) as error:
            build_model(data)
        (issue,) = error.value.refusals
        assert issue.rule == "names-two"
        assert "v/lane[2]" in issue.message
    else:
        model = build_model(data)
        assert model.nodes.column("location").decode([0]) == ["p"]
        selection = model.links.rows([f"w[{coordinate}]"])
        assert model.links.effective("capacity").value.decode(selection) == [10]


def test_circuits_wait_for_the_carriers_made_by_a_grouped_family() -> None:
    model = build_model(
        {
            "physical": {
                "p": {},
                "q": {},
                "r": {},
                "lane": {
                    "expand": {"vars": [{"end": {"nodes": ["x", "y"], "group_by": "attrs.end"}}]},
                    "ends": ["$end", "q"],
                },
            },
            "network": {
                "nodes": {"a": {}, "b": {"location": "q"}, "x": {"attrs.end": "p"}, "y": {"attrs.end": "r"}},
                "links": {"w": {"ends": ["a", "b"], "capacity": 10, "via": {"lane[p]": 2}}},
            },
            "rules": [
                {"links": "w", "match": {"capacity": 10}, "set": {"attrs.placed": True}},
                {"nodes": "a", "set": {"location": "p"}},
            ],
        }
    )
    assert model.links.column("attrs.placed").decode([0]) == [True]
    assert model.physical.address(model.links.relation("runs_over").targets) == ["lane[p]"]


def test_distinct_group_bindings_each_name_one_carrier() -> None:
    model = build_model(
        {
            "physical": {"p": {}, "q": {}, "x": {"ends": ["p", "q"], "physical": {"lane": {"count": 2}}}},
            "network": {
                "nodes": {"a": {}, "b": {"location": "q"}, "inventory": {"attrs.slot": 1}},
                "links": {"w": {"ends": ["a", "b"]}},
            },
            "rules": [
                {
                    "links": "w",
                    "expand": {"vars": [{"k": {"nodes": "inventory", "group_by": "attrs.slot"}}]},
                    "set": {"capacity": 5, "via": {"x/lane[$k]": 1}},
                },
                {
                    "nodes": "a",
                    "expand": {"vars": [{"c": {"links": "w", "group_by": "capacity"}}]},
                    "set": {"location": "p"},
                },
            ],
        }
    )
    assert model.physical.address(model.links.relation("runs_over").targets) == ["x/lane[1]"]
    assert model.links.effective("capacity").value.decode([0]) == [5]
    assert model.nodes.column("location").decode(model.nodes.rows(["a"])) == ["p"]


def test_placement_waits_for_location_of_an_inherited_end() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "physical": {
                    "p": {},
                    "q": {},
                    "r": {},
                    "u": {"ends": ["p", "q"], "physical": {"lane": {"count": 1}}},
                    "w": {"ends": ["r", "q"], "physical": {"lane": {"count": 1}}},
                },
                "network": {
                    "nodes": {"a": {}, "b": {}},
                    "links": {
                        "bundle": {
                            "ends": ["a", "b"],
                            "links": {"wire": {"capacity": 10, "via": {"*/lane[1]": 2}}},
                        },
                    },
                },
                "rules": [
                    {
                        "nodes": "a",
                        "expand": {"vars": [{"c": {"links": "bundle/wire", "group_by": "capacity"}}]},
                        "set": {"location": "p"},
                    }
                ],
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "names-two"
    assert "Name the specific carrier" in issue.message


@pytest.mark.parametrize("lengths", [(None,), (12, None), (None, 12), (12, 9)])
def test_physical_end_selection_counts_inherited_lengths(lengths: tuple[int | None, ...]) -> None:
    rooms: dict[str, object] = {"room": {"count": len(lengths)}}
    for i, length in enumerate(lengths, 1):
        if length is not None:
            rooms[f"room[{i}]"] = {"length": length}
    data = {
        "physical": {
            "f": {"ends": [{"physical": "site/room", "match": {"length": 12}}, "remote"]},
            "remote": {},
            "site": {"length": 12, "physical": rooms},
        }
    }
    if len(lengths) == 2 and 9 not in lengths:
        with pytest.raises(Refused) as error:
            build_model(data)
        (issue,) = error.value.refusals
        assert issue.rule == "names-two"
        assert set(issue.elements) == {"site/room[1]", "site/room[2]"}
    else:
        table = build_model(data).physical
        assert table.effective("ends").value.decode(table.rows(["f"])) == [("site/room[1]", "remote")]


def test_segment_length_keeps_the_decimal_integer_of_a_whole_float() -> None:
    unit = 1.0000000000000001e18
    length = 1_000_000_000_000_000_100
    table = build_model(
        {
            "physical": {
                "a": {},
                "b": {},
                "segment": {"ends": ["a", "b"], "length": unit},
                "route": {"segments": ["segment"]},
            },
        }
    ).physical
    assert table.effective("length").value.decode(table.rows(["route"])) == [length]


def test_physical_end_selection_waits_for_a_rule_writing_the_inherited_length() -> None:
    table = build_model(
        {
            "physical": {
                "f": {"ends": [{"physical": "site/room", "match": {"length": 12}}, "remote"]},
                "remote": {},
                "site": {"physical": {"room": {}}},
            },
            "rules": [{"physical": "site", "set": {"length": 12}}],
        }
    ).physical
    assert table.effective("ends").value.decode(table.rows(["f"])) == [("site/room", "remote")]


@pytest.mark.parametrize(
    ("mode", "sizes"),
    (
        ("one", (512, 1024, 2048)),
        ("many", (48, 96, 192)),
        ("unknown", (512, 1024, 2048)),
        # With fewer links, the rest of the build can hide a list scan per link.
        ("circuits", (4000, 8000, 16000)),
        ("refinement", (150, 300, 600)),
        ("course-many", (40, 80, 160)),
        ("course-one", (150, 300, 600)),
        ("course-shared", (600, 1200, 2400)),
    ),
)
def test_entire_physical_read_growth(mode: Mode, sizes: tuple[int, int, int]) -> None:
    verify(build_model(document(mode, 2)), mode, 2)
    inputs = [document(mode, size) for size in sizes]
    samples: list[list[int]] = [[] for _ in sizes]
    # Charge Python and native work on this thread. Interleave sizes and keep
    # cyclic collection of unrelated objects outside the measured builds.
    collecting = gc.isenabled()
    gc.disable()
    try:
        for _ in range(3):
            for size, records, readings in zip(sizes, inputs, samples, strict=True):
                start = thread_time_ns()
                model = build_model(records)
                readings.append(thread_time_ns() - start)
                verify(model, mode, size)
                del model
    finally:
        if collecting:
            gc.enable()
    times = [median(readings) for readings in samples]
    assert min(times) > 0
    assert times[-1] <= 3.25 * times[-2] and times[-1] <= 7.5 * times[0], (mode, sizes, times)


@pytest.mark.parametrize("reverse", [False, True])
def test_chains_and_circuits_read_exact_decimal_values(reverse: bool) -> None:
    physical: dict[str, object] = {"a": {}, "z": {}, "path": {}}
    parts: list[str] = []
    ends = ["a", "p1", "p2", "z"]
    for name in ends[1:-1]:
        physical[name] = {}
    for index, length in enumerate((0.1, 0.2, 0.3)):
        part = f"s{index}"
        physical[part] = {"ends": ends[index : index + 2], "length": length}
        parts.append(part)
    physical["path"] = {"segments": parts[::-1] if reverse else parts}
    records: dict[str, object] = {
        "physical": physical,
        "network": {
            "nodes": {"u": {"location": "a"}, "v": {"location": "z"}},
            "links": {"wire": {"ends": ["u", "v"], "capacity": 0.6, "via": {"path": 3}}},
        },
    }
    model = build_model(records)
    (row,) = model.links.rows(["wire"])
    assert model.links.effective("capacity").value.decode([int(row)]) == [0.6]
    length = Fraction(3, 5)
    assert model.physical.effective("length").value.decode(model.physical.rows(["path"])) == [length]
    choice = select(model, {"links": "wire", "match": {"capacity": 0.6}})
    assert choice.rows.tolist() == [row]


@pytest.mark.parametrize("written_ends", [False, True])
def test_via_over_a_broken_chain_reports_only_the_chain_error(written_ends: bool) -> None:
    path: dict[str, object] = {"segments": ["s1", "s2"]}
    if written_ends:
        path["ends"] = ["a", "z"]
    records: dict[str, object] = {
        "physical": {
            "a": {},
            "p": {},
            "q": {},
            "z": {},
            "s1": {"ends": ["a", "p"]},
            "s2": {"ends": ["q", "z"]},
            "path": path,
        },
        "network": {
            "nodes": {"u": {"location": "a"}, "v": {"location": "z"}},
            "links": {"wire": {"ends": ["u", "v"], "via": "path", "capacity": 10}},
        },
    }
    with pytest.raises(Refused) as wrong:
        build_model(records)
    (issue,) = wrong.value.refusals
    assert issue.rule == "broken-chain"
    assert issue.places[0].key_path == ("physical", "path", "segments")


@pytest.mark.parametrize("pieces", [[["a", "p"], ["q", "z"]], [["a", "p"], ["p", "q"], ["q", "a"]]])
def test_unsurveyed_segment_is_refused_before_gaps_and_rings(pieces: list[list[str]]) -> None:
    physical: dict[str, object] = {name: {} for name in ("a", "p", "q", "z", "opaque")}
    segments = [f"s{index}" for index in range(len(pieces))]
    physical.update({name: {"ends": ends} for name, ends in zip(segments, pieces, strict=True)})
    physical["path"] = {"segments": ["opaque", *segments]}
    with pytest.raises(Refused, match="segment names a place 'opaque'") as error:
        build_model({"physical": physical})
    assert [(issue.rule, issue.places[0].key_path) for issue in error.value.refusals] == [
        ("wrong-kind", ("physical", "path", "segments", Index(0)))
    ]
    physical["path"] = {"segments": segments}
    with pytest.raises(Refused) as malformed:
        build_model({"physical": physical})
    assert malformed.value.refusals[0].rule == "broken-chain"


@pytest.mark.parametrize("parts", [("s", "u", "t"), ("u", "u")])
def test_a_chain_cannot_revisit_the_same_place(parts: tuple[str, ...]) -> None:
    physical = {
        "a": {},
        "b": {},
        "c": {},
        "s": {"ends": ["a", "b"]},
        "t": {"ends": ["a", "c"]},
        "u": {"ends": ["a", "b"]},
        "path": {"segments": parts},
    }
    with pytest.raises(Refused) as error:
        build_model({"physical": physical})
    assert [(issue.rule, issue.places[0].key_path) for issue in error.value.refusals] == [
        ("broken-chain", ("physical", "path", "segments"))
    ]


def test_open_chain_ends_do_not_use_a_carrier_as_a_place() -> None:
    physical: dict[str, object] = {
        "site": {"physical": {"room": {}, "duct": {}}},
        "elsewhere": {},
        "first": {},
        "middle": {"ends": ["site", "elsewhere"]},
        "last": {},
        "path": {"ends": ["site", "site/room"], "segments": ["first", "middle", "last"]},
    }
    with pytest.raises(Refused, match="segment names a place") as error:
        build_model({"physical": physical})
    assert [issue.elements for issue in error.value.refusals] == [("first",), ("last",)]


@pytest.mark.parametrize("location", ["east", "far"])
def test_placement_over_a_partially_surveyed_wrapped_chain(location: str) -> None:
    document = {
        "physical": {
            "west": {},
            "mid": {},
            "east": {},
            "far": {},
            "duct": {},
            "first": {"ends": ["west", "mid"]},
            "second": {"ends": ["mid", "east"]},
            "path": {"segments": ["duct", "first", "second"]},
            "wrapper": {"segments": ["path"]},
        },
        "network": {
            "nodes": {"a": {"location": "west"}, "b": {"location": location}},
            "links": {"wire": {"ends": ["a", "b"], "via": "wrapper", "capacity": 10}},
        },
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    assert all(issue.rule == "wrong-kind" for issue in error.value.refusals)
    assert any("ends" in issue.message or "duct" in issue.message for issue in error.value.refusals)


@pytest.mark.parametrize("writes_ends", [False, True], ids=["takes-course-ends", "writes-ends"])
def test_single_partially_surveyed_course_with_known_ends(writes_ends: bool) -> None:
    rail: dict[str, object] = {"segments": ["route"]}
    if writes_ends:
        rail["ends"] = ["a", "b"]
    document = {
        "physical": {
            "a": {},
            "b": {},
            "j": {},
            "s1": {"ends": ["a", "j"], "length": 2},
            "s2": {"length": 3},
            "route": {"ends": ["a", "b"], "segments": ["s1", "s2"]},
            "rail": rail,
        },
        "network": {
            "nodes": {"A": {"location": "a"}, "B": {"location": "b"}},
            "links": {"wire": {"ends": ["A", "B"], "via": "rail", "capacity": 10}},
        },
    }
    with pytest.raises(Refused) as wrong:
        build_model(document)
    assert all(issue.rule == "wrong-kind" for issue in wrong.value.refusals)
    assert any("ends" in issue.message or "s2" in issue.message for issue in wrong.value.refusals)


def test_indexed_carrier_matches_one_device_around_and_one_inside() -> None:
    model = build_model(
        {
            "physical": {
                "west": {"physical": {"room": {}}},
                "east": {"physical": {"room": {}}},
                "far": {},
                "duct": {
                    "ends": ["west", "east"],
                    "physical": {
                        "first": {"ends": ["/west/room", "/east"]},
                    },
                },
            },
            "network": {
                "nodes": {"a": {"location": "west"}, "b": {"location": "east/room"}},
                "links": {"wire": {"ends": ["a", "b"], "via": "duct/first", "capacity": 10}},
            },
        }
    )
    assert model.physical.address(model.links.relation("runs_over").targets_at(0)) == ["duct/first"]


def test_shared_course_provenance_can_be_sliced_and_read_flat() -> None:
    model = build_model(document("course-shared", 12))
    first, second = model.physical.rows(["path0[8]", "path0[1]"]).tolist()
    (absent,) = model.physical.rows(["p0-0"]).tolist()
    provenance = model.physical.effective("length").places
    selected = provenance.take([first, absent, second])
    assert selected.offsets.tolist() == [0, 12, 12, 24]
    origin = provenance.targets_at(first)
    assert selected.targets_at(0).tolist() == selected.targets_at(2).tolist() == origin.tolist()
    assert selected.targets_at(1).tolist() == []
    assert selected.targets.tolist() == origin.tolist() * 2
    assert not selected.targets.flags.writeable


def test_bound_ends_still_require_the_survey_of_a_named_course() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "physical": {
                    "a": {},
                    "b": {},
                    "c": {},
                    "j": {},
                    "first": {"ends": ["a", "j"]},
                    "last": {"ends": ["b", "c"]},
                    "opaque": {},
                    "return": {"ends": ["c", "j"]},
                    "inner": {"ends": ["a", "c"], "segments": ["first", "opaque", "last"]},
                    "middle": {"ends": ["a", "c"], "segments": ["inner"]},
                    "outer": {"segments": ["middle", "return"]},
                }
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "wrong-kind"
    assert issue.places[0].key_path == ("physical", "inner", "segments", Index(1))


@pytest.mark.parametrize(
    ("surveyed", "selected", "reads"),
    [(True, "bay[1]", True), (True, "bay[2]", False), (False, "bay[2]", False)],
)
def test_course_ends_under_an_enclosing_site(surveyed: bool, selected: str, reads: bool) -> None:
    physical: dict[str, object] = {
        "west": {},
        "mid": {},
        "site": {"physical": {"floor": {"physical": {"bay": {"count": 2}}}}},
        "left": {"ends": ["west", "site/floor"], "segments": ["fibre"] if surveyed else ["fibre", "opaque"]},
        "fibre": {"ends": ["west", "site/floor/bay[1]" if surveyed else "mid"], "length": 2},
        "opaque": {"length": 3},
        "route": {"ends": ["west", f"site/floor/{selected}"], "segments": ["left"]},
    }
    if reads:
        model = build_model({"physical": physical})
        row = model.physical.rows(["route"])
        assert model.physical.effective("length").value.decode(row) == [2]
    else:
        with pytest.raises(Refused) as error:
            build_model({"physical": physical})
        expected = (
            ("broken-chain", ("physical", "route", "segments"))
            if surveyed
            else ("wrong-kind", ("physical", "left", "segments", Index(1)))
        )
        assert [(issue.rule, issue.places[0].key_path) for issue in error.value.refusals] == [expected]


@pytest.mark.parametrize("kind", ["physical", "domains", "failures"])
def test_a_refused_preview_is_not_reused_across_physical_levels(kind: str) -> None:
    records: dict[str, object] = {
        "physical": {
            "a": {},
            "b": {},
            "span": {"ends": ["a", "b"], "length": 7},
            "route": {"ends": ["a", "b"], "segments": ["span"], "physical": {"port": {"ends": ["/a", "/b"]}}},
        },
        "network": {"nodes": {"device": {}}},
        "rules": [{"nodes": "device", "set": {"attrs.seen": True}}],
    }
    # A keyed member of an undeclared family is refused by the declared tables themselves.
    section = records.setdefault(kind, {})
    assert isinstance(section, dict)
    section["ghost[2]"] = {"length": 1} if kind == "physical" else {}
    with pytest.raises(Refused) as error:
        build_model(records)
    assert [issue.rule for issue in error.value.refusals] == ["name-does-not-resolve"]
