"""One-way propagation delays read from the model's physical and forwarding records."""

from fractions import Fraction as F
from pathlib import Path
from typing import Any

import pytest

from netlab_model import (
    Absent,
    DirectedLink,
    Refused,
    ask,
    build_model,
    load_model,
    resolved_network,
    save_model,
)


def span(a: str, b: str, **facts: object) -> dict[str, Any]:
    return {"ends": [a, b], **facts}


def glass(a: str, b: str, **facts: object) -> dict[str, Any]:
    return span(a, b, delay_per_length=0.005, **facts)


def plant() -> dict[str, Any]:
    return {
        **{site: {} for site in ("NY", "CLE", "CHI", "ATL", "X", "Y", "Z", "W")},
        "NY-CLE": glass("NY", "CLE", length=800),
        "CLE-CHI": glass("CLE", "CHI", length=500, delay=3.1),
        "north": glass("NY", "CHI", segments=["NY-CLE", "CLE-CHI"]),
        "NY-ATL": glass("NY", "ATL", length=1400, physical={"pair": {"count": 3}}),
        "ATL-CHI": glass("ATL", "CHI", length=1100),
        "south": glass("NY", "CHI", segments=["NY-ATL", "ATL-CHI"]),
        "west": glass("X", "Y", length=800, delay=7),
        "gap": glass("Y", "Z"),
        "tail": glass("Z", "W", length=100),
        "route": glass("X", "Z", segments=["west", "gap"], length=1500),
    }


def document(
    physical: dict[str, Any], a: str, b: str, *, via: str | dict[str, int] | None = None, **facts: object
) -> dict[str, Any]:
    return {
        "units": {"time": "ms"},
        "physical": physical,
        "network": {
            "nodes": {"ny": {"location": a}, "chi": {"location": b}},
            "links": {
                "main": {"ends": ["ny", "chi"], "capacity": 100, **({"via": via} if via else {}), **facts}
            },
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"main": {"source": "ny", "destination": "chi", "rate": 1}},
        "questions": {"placed": {"type": "placement", "demands": "main"}},
    }


def delays(doc: dict[str, Any], from_ny: int | F, from_chi: int | F | None = None) -> None:
    model = build_model(doc)
    network = ask(model, "placed").network
    assert network.delay_refusals == {}
    assert network.require_delay() is network.delay
    by_sender = {
        model.nodes.addresses[int(nodes[0])]: column.value_at(0)
        for nodes, column in ((network.a, network.delay.from_a), (network.b, network.delay.from_b))
    }
    assert by_sender == {"ny": from_ny, "chi": from_ny if from_chi is None else from_chi}
    assert all(not isinstance(v, float) for v in by_sender.values())
    assert network.units.time == doc["units"].get("time", "s")


def refusal(doc: dict[str, Any], rule: str, detail: str, pieces: tuple[str, ...]) -> None:
    model = build_model(doc)
    network = ask(model, "placed").network
    assert network.delay.from_a.decode(range(1)) == [Absent()]
    assert network.delay.from_b.decode(range(1)) == [Absent()]
    wire = int(network.link_rows[0])
    identity = model.links.identity(wire)
    ends = ("chi", "ny")
    assert tuple(network.delay_refusals) == tuple(
        DirectedLink(wire, int(model.nodes.rows([end])[0])) for end in ends
    )
    for end, issue in zip(ends, network.delay_refusals.values(), strict=True):
        assert (issue.rule, issue.message, issue.elements) == (
            rule,
            f"{identity}, sent from {end}: {detail}",
            (identity, end, *pieces),
        )
        assert issue.places
    with pytest.raises(Refused) as error:
        network.require_delay()
    assert error.value.refusals == tuple(network.delay_refusals.values())


@pytest.mark.parametrize(
    ("carrier", "a", "b", "delay"),
    [
        ("NY-CLE", "NY", "CLE", 4),
        ("CLE-CHI", "CLE", "CHI", F(31, 10)),
        ("north", "NY", "CHI", F(71, 10)),
        ("south", "NY", "CHI", F(25, 2)),
        ("route", "X", "Z", F(21, 2)),
        ("NY-ATL/pair[1]", "NY", "ATL", 7),
    ],
)
def test_element_rows(carrier: str, a: str, b: str, delay: int | F) -> None:
    delays(document(plant(), a, b, via=carrier), delay)


def test_close_gaps_at_one_rate() -> None:
    physical = plant()
    physical["west"]["delay"] = 8
    doc = document(physical, "X", "Z", via="route")
    delays(doc, F(23, 2))
    physical["west"]["delay"] = 7
    physical["gap"]["ends"] = ["Y", "W"]
    physical["gap-b"] = glass("W", "Z")
    physical["route"]["segments"].append("gap-b")
    delays(doc, F(21, 2))
    physical["gap-b"]["delay_per_length"] = 0.0034
    refusal(
        doc,
        "missing-fact",
        "gap, gap-b: the remainder of route has different media. Write the length or delay of a gap",
        ("gap", "gap-b"),
    )
    physical["gap-b"].pop("delay_per_length")
    refusal(doc, "missing-fact", "gap-b: write its delay_per_length or delay", ("gap-b",))


def test_unclosed_and_untimed_pieces() -> None:
    physical = plant()
    doc = document(physical, "X", "Z", via="route")
    delays(doc, F(21, 2))
    del physical["west"]["length"]
    refusal(doc, "missing-fact", "west: write its length to find the remainder of route", ("west",))
    del physical["route"]["length"]
    refusal(
        doc,
        "missing-fact",
        "gap: write its length or delay, or the length of a chain that contains it",
        ("gap",),
    )
    physical["bare"] = span("X", "Z", length=600)
    refusal(
        document(physical, "X", "Z", via="bare"),
        "missing-fact",
        "bare: write its delay_per_length or delay",
        ("bare",),
    )


def test_flat_folded_and_measured_layout() -> None:
    physical = plant()
    physical["whole"] = glass("X", "W", segments=["west", "gap", "tail"], length=1500)
    doc = document(physical, "X", "W", via="whole")
    # 7 measured over 800 km, plus 600 km of gap and 100 km of tail, both at 1/200 ms/km.
    delays(doc, F(21, 2))
    physical["sub"] = glass("X", "Z", segments=["west", "gap"])
    physical["whole"]["segments"] = ["sub", "tail"]
    delays(doc, F(21, 2))
    physical["whole"]["length"] = 850
    refusal(doc, "rule-refused", "whole: its length is less than the lengths inside it", ("whole",))
    physical["whole"]["length"] = 1500
    refusal(
        document(physical, "X", "Z", via="sub"),
        "missing-fact",
        "gap: write its length or delay, or the length of a chain that contains it",
        ("gap",),
    )
    del physical["gap"]["delay_per_length"]
    refusal(doc, "missing-fact", "gap: write its delay_per_length or delay", ("gap",))
    physical["gap"]["delay_per_length"] = 0.005
    del physical["whole"]["length"]
    physical["sub"]["length"] = 1400
    delays(doc, F(21, 2))
    # A measurement hides the open gap, and is usable even without a known length.
    del physical["sub"]["length"]
    physical["sub"]["delay"] = 9.5
    physical["whole"]["length"] = 1500
    delays(doc, 10)
    physical["sub"]["delay"] = 6
    with pytest.raises(Refused) as error:
        build_model(doc)
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "rule-refused",
        "sub: stated delay 6 is less than 7 measured inside it",
        ("sub",),
    )
    assert issue.places[0].key_path == ("physical", "sub", "delay")


def test_nested_measurements_are_not_counted_twice_or_replaced_by_calculated_delay() -> None:
    physical = plant()
    physical["north"]["delay"] = 3.1
    physical["outer"] = span("NY", "CHI", segments=["north"], delay=3.1)
    doc = document(physical, "NY", "CHI", via="outer")
    delays(doc, F(31, 10))
    physical["north"]["delay"] = 3
    with pytest.raises(Refused) as error:
        build_model(doc)
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message) == (
        "rule-refused",
        "north: stated delay 3 is less than 3.1 measured inside it",
    )


def test_held_medium_and_disjoint_rule_selection() -> None:
    physical = plant()
    physical["NY-ATL"].pop("delay_per_length")
    doc = document(physical, "NY", "ATL", via="NY-ATL/pair[3]")
    doc["rules"] = [
        {"physical": "NY-ATL/pair[3]", "set": {"attrs.medium": "hollow"}},
        {"physical": "**", "match": {"attrs.medium": {"exists": False}}, "set": {"delay_per_length": 0.005}},
        {"physical": "**", "match": {"attrs.medium": "hollow"}, "set": {"delay_per_length": 0.0034}},
    ]
    delays(doc, F(119, 25))
    physical["NY-ATL"]["delay"] = 7.3
    refusal(
        doc,
        "missing-rule",
        "NY-ATL: measured for another medium; state the delay of NY-ATL/pair[3]",
        ("NY-ATL",),
    )
    doc["network"]["links"]["main"]["via"] = "NY-ATL/pair[1]"
    delays(doc, F(73, 10))
    del doc["rules"][1]["match"]
    with pytest.raises(Refused) as error:
        build_model(doc)
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert "delay_per_length" in issue.message


def test_a_holder_sum_is_not_itself_measured() -> None:
    physical = {
        "X": {},
        "Y": {},
        "Z": {},
        "first": glass("X", "Y", length=800),
        "last": glass("Y", "Z", length=600),
        "holder": glass(
            "X", "Z", segments=["first", "last"], physical={"child": {"delay_per_length": 0.0034}}
        ),
    }
    doc = document(physical, "X", "Z", via="holder/child")
    delays(doc, F(119, 25))
    physical["first"]["delay"] = 4.2
    refusal(
        doc,
        "missing-rule",
        "first: measured for another medium; state the delay of holder/child",
        ("first",),
    )
    physical["first"]["delay_per_length"] = 0.0034
    # The measured section stays 4.2 and the other 600 km take 2.04.
    delays(doc, F(156, 25))
    physical["holder"]["physical"]["child"]["delay"] = 0
    delays(doc, 0)


def test_held_open_gap_can_be_closed_in_an_outer_chain() -> None:
    physical = plant()
    physical["gap"].pop("delay_per_length")
    physical["gap"]["physical"] = {"fibre": {"delay_per_length": 0.0034}}
    physical["route"]["segments"] = ["west", "gap/fibre"]
    delays(document(physical, "X", "Z", via="route"), F(469, 50))


def test_measured_subchain_covers_its_known_segment_lengths() -> None:
    physical = plant()
    physical["gap"]["length"] = 200
    physical["sub"] = span("X", "Z", segments=["west", "gap"], delay=8)
    physical.pop("route")
    physical["tail"].pop("length")
    physical["whole"] = span("X", "W", segments=["sub", "tail"], length=1500)
    doc = document(physical, "X", "W", via="whole")
    # The measurement covers 1,000 km. The open tail accounts for 500 km at 0.005.
    delays(doc, F(21, 2))
    physical["whole"]["length"] = 1000
    delays(doc, 8)


def test_rate_and_measurement_at_numeric_boundaries() -> None:
    physical = {"X": {}, "Y": {}, "cable": span("X", "Y", length=800000, delay_per_length=0.000000005)}
    doc = document(physical, "X", "Y", via="cable")
    doc["units"] = {"length": "m", "time": "s"}
    delays(doc, F(1, 250))
    doc["units"].pop("time")
    delays(doc, F(1, 250))
    physical["cable"]["length"] = 2**65
    physical["cable"]["delay_per_length"] = 0.5
    delays(doc, 2**64)
    physical["cable"]["delay_per_length"] = 0
    delays(doc, 0)


def test_link_measurement_and_circuit_agreement() -> None:
    physical = plant()
    doc = document(physical, "NY", "CHI", via={"north": 2, "south": 0})
    delays(doc, F(71, 10))
    link = doc["network"]["links"]["main"]
    link["delay"] = {"ny": 7.3, "chi": 7}
    delays(doc, F(73, 10), 7)
    link["via"]["south"] = 1
    detail = "circuits of unequal delay: north (7.1), south (12.5). Write each circuit as a held link"
    refusal(doc, "missing-rule", detail, ("north", "south"))
    link["delay"] = 7
    refusal(doc, "missing-rule", detail, ("north", "south"))
    del link["delay"]
    refusal(doc, "missing-rule", detail, ("north", "south"))
    physical["bare"] = span("NY", "CHI", length=600)
    link["via"] = {"bare": 1, "north": 2, "south": 1}
    link["delay"] = 7
    refusal(doc, "missing-rule", detail, ("north", "south"))
    del link["via"]["south"]
    delays(doc, 7)
    del link["delay"]
    refusal(doc, "missing-fact", "bare: write its delay_per_length or delay", ("bare",))


def test_circuits_may_share_the_measured_or_derived_delay() -> None:
    physical = plant()
    doc = document(physical, "NY", "ATL", via={"NY-ATL/pair[1]": 2, "NY-ATL/pair[2]": 1})
    delays(doc, 7)
    # A rule changes just one rail without changing its carrier or circuit count.
    doc["rules"] = [{"physical": "NY-ATL/pair[2]", "set": {"delay_per_length": 0.0034}}]
    refusal(
        doc,
        "missing-rule",
        "circuits of unequal delay: NY-ATL/pair[1] (7), NY-ATL/pair[2] (4.76)."
        " Write each circuit as a held link",
        ("NY-ATL/pair[1]", "NY-ATL/pair[2]"),
    )


def test_a_held_wire_reads_its_holder_by_sending_side() -> None:
    physical = plant()
    doc = document(physical, "NY", "CHI", via="north")
    docs = doc["network"]
    docs["nodes"]["ny"]["nodes"] = {"r": {}}
    docs["nodes"]["chi"]["nodes"] = {"r": {}}
    link = docs["links"]["main"]
    link.pop("capacity")
    link["links"] = {"wire": {"ends": ["ny/r", "chi/r"], "capacity": 100}}
    doc["demands"]["main"].update(source="ny/r", destination="chi/r")
    first = resolved_network(build_model(doc))
    assert first.delay.from_a.decode(range(1)) == [F(71, 10)]
    assert first.delay.from_b.decode(range(1)) == [F(71, 10)]
    link["delay"] = {"ny": 8, "chi": 7}
    second = resolved_network(build_model(doc))
    assert second.delay.from_a.decode(range(1)) == [7]
    assert second.delay.from_b.decode(range(1)) == [8]


def test_a_held_wire_can_cross_its_holders_column_order() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"g": {"nodes": {"m": {"nodes": {"a": {}}}, "z": {}}}},
                "links": {
                    "holder": {
                        "ends": ["g", "g/m"],
                        "delay": {"g": 7, "g/m": 8},
                        "links": {"wire": {"ends": ["g/m/a", "g/z"], "capacity": 10}},
                    },
                },
            },
        }
    )
    network = resolved_network(model)
    pair = network.require_delay()
    assert model.nodes.address([int(network.a[0]), int(network.b[0])]) == ["g/m/a", "g/z"]
    assert pair.from_a.decode(range(1)) == [8]
    assert pair.from_b.decode(range(1)) == [7]


def test_link_delay_resolved_after_model_round_trip(tmp_path: Path) -> None:
    doc = document(plant(), "NY", "CHI", delay={"ny": 7.3, "chi": 7})
    doc["network"]["links"]["bare"] = {"ends": ["ny", "chi"], "capacity": 0, "via": {"north": 0}}
    model = build_model(doc)
    path = tmp_path / "model.netlab"
    save_model(model, path)
    restored = load_model(path)
    before = resolved_network(model)
    after = resolved_network(restored)
    for pair in (before.delay, after.delay):
        assert pair.from_a.decode(range(2)) == [Absent(), 7]
        assert pair.from_b.decode(range(2)) == [Absent(), F(73, 10)]
    assert before.delay_refusals == after.delay_refusals
    assert [r.rule for r in after.delay_refusals.values()] == ["missing-fact", "missing-fact"]


def test_empty_forwarding_network_has_no_missing_directions() -> None:
    network = resolved_network(build_model({}))
    assert network.delay_refusals == {}
    pair = network.require_delay()
    assert pair.from_a.decode(range(0)) == pair.from_b.decode(range(0)) == []


def test_an_unused_region_still_needs_both_directions() -> None:
    doc = document(plant(), "NY", "CHI", delay=2)
    doc["network"]["nodes"].update(u={}, v={})
    doc["network"]["links"]["unused"] = {"ends": ["u", "v"], "capacity": 1}
    model = build_model(doc)
    network = ask(model, "placed").network
    assert network.delay.from_a.decode(range(2)) == [2, Absent()]
    assert network.delay.from_b.decode(range(2)) == [2, Absent()]
    with pytest.raises(Refused) as error:
        network.require_delay()
    assert [issue.elements for issue in error.value.refusals] == [
        ("unused (u, v)", "u"),
        ("unused (u, v)", "v"),
    ]
    assert [issue.rule for issue in error.value.refusals] == ["missing-fact", "missing-fact"]
    doc["rules"] = [{"links": "**", "match": {"via": {"exists": False}}, "set": {"delay": 0}}]
    doc["network"]["links"]["main"].update(via="north")
    network = ask(build_model(doc), "placed").network
    assert network.require_delay().from_a.decode(range(2)) == [2, 0]
    assert network.require_delay().from_b.decode(range(2)) == [2, 0]


def test_no_carrier_and_no_measured_delay() -> None:
    refusal(
        document(plant(), "NY", "CHI"),
        "missing-fact",
        "write its delay, or name a carrier with a delay or with length and delay_per_length",
        (),
    )


@pytest.mark.parametrize(
    ("value", "code", "detail"),
    [
        ({"ny": 7}, "presence", "delay on main (chi, ny) must state both sending ends. Write chi"),
        (
            {"ny": 7, "chi": 8, "other": 2},
            "not-its-end",
            "'other' is not a sending end for delay on main (chi, ny). Write an end: chi, ny",
        ),
    ],
)
def test_delay_map_requires_exactly_the_sending_ends(value: object, code: str, detail: str) -> None:
    doc = document(plant(), "NY", "CHI", delay={"ny": 7, "chi": 8})
    doc["network"]["nodes"]["other"] = {}
    delays(doc, 7, 8)
    doc["network"]["links"]["main"]["delay"] = value
    with pytest.raises(Refused) as error:
        build_model(doc)
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message) == (code, detail)


@pytest.mark.parametrize(
    ("position", "field", "value", "code"),
    [
        ("link", "delay", -1, "range"),
        ("link", "delay", {"ny": 0, "chi": -1}, "range"),
        ("cable", "delay", -1, "range"),
        ("cable", "delay_per_length", -1, "range"),
        ("cable", "delay", float("inf"), "missing-rule"),
        ("place", "delay", 0, "wrong-kind"),
    ],
)
def test_invalid_delay_facts(position: str, field: str, value: object, code: str) -> None:
    doc = document(plant(), "NY", "CHI", via="north")
    delays(doc, F(71, 10))
    item = {
        "link": doc["network"]["links"]["main"],
        "cable": doc["physical"]["north"],
        "place": doc["physical"]["NY"],
    }[position]
    item[field] = value
    with pytest.raises(Refused) as error:
        build_model(doc)
    (issue,) = error.value.refusals
    assert issue.rule == code
    if code == "missing-rule":
        assert issue.message == "expected text, a boolean or a finite number"
        assert issue.places[0].key_path == ("physical", "north", field)
    else:
        assert field in issue.message


def test_a_stated_delay_covers_measurements_below_an_unmeasured_chain() -> None:
    physical = plant()
    # `inner` measures nothing itself; `west` inside it measures 7 ms.
    physical["inner"] = span("X", "Z", segments=["west", "gap"])
    physical["outer"] = span("X", "Z", segments=["inner"], delay=6)
    with pytest.raises(Refused) as error:
        build_model(document(physical, "X", "Z", via="outer"))
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "rule-refused",
        "outer: stated delay 6 is less than 7 measured inside it",
        ("outer",),
    )


def test_a_held_wire_takes_its_own_carrier_before_its_holders_delay() -> None:
    doc = document(plant(), "NY", "CHI", delay=9)
    doc["network"]["nodes"]["ny"]["nodes"] = {"r": {}}
    doc["network"]["nodes"]["chi"]["nodes"] = {"r": {}}
    link = doc["network"]["links"]["main"]
    link.pop("capacity")
    link["links"] = {"wire": {"ends": ["ny/r", "chi/r"], "capacity": 100, "via": "south"}}
    doc["demands"]["main"].update(source="ny/r", destination="chi/r")
    network = resolved_network(build_model(doc))
    # 1,400 + 1,100 km at 1/200 ms/km, not the holder's 9.
    assert network.delay.from_a.decode(range(1)) == [F(25, 2)]
    assert network.delay.from_b.decode(range(1)) == [F(25, 2)]


def test_a_held_element_that_states_no_coefficient_keeps_its_holders_media() -> None:
    physical = plant()
    physical["s1"] = glass("X", "Y", length=100)
    physical["s2"] = span("Y", "Z", length=100, delay_per_length=0.0034)
    physical["c"] = glass("X", "Z", segments=["s1", "s2"], physical={"f": {}})
    # 100 x 0.005 + 100 x 0.0034; the chain's own 0.005 reaches `f` but is not `f`'s own medium.
    delays(document(physical, "X", "Z", via="c/f"), F(21, 25))


@pytest.mark.parametrize("field", ["metric", "delay"])
def test_two_rules_cannot_each_write_part_of_a_sending_end_map(field: str) -> None:
    doc = document(plant(), "NY", "CHI", via="north")
    doc["rules"] = [
        {"links": "main", "set": {field: {"ny": 1}}},
        {"links": "main", "set": {field: {"chi": 2}}},
    ]
    with pytest.raises(Refused) as error:
        build_model(doc)
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert issue.message.startswith(f"main (chi, ny): conflicting statements for {field}")


@pytest.mark.parametrize("second_rate", [None, 0.004])
def test_a_held_medium_applies_before_its_duct_closes_the_gaps(second_rate: float | None) -> None:
    physical = {
        **{site: {} for site in ("A", "B", "C", "D")},
        "known": glass("A", "B", length=400),
        "g": glass("B", "C"),
        "h": span("C", "D", **({"delay_per_length": second_rate} if second_rate is not None else {})),
        "duct": span(
            "A",
            "D",
            length=1000,
            segments=["known", "g", "h"],
            physical={"fibre": {"delay_per_length": 0.0034}, "empty": {}},
        ),
    }
    delays(document(physical, "A", "D", via="duct/fibre"), F(17, 5))
    detail = (
        "h: write its delay_per_length or delay"
        if second_rate is None
        else "g, h: the remainder of duct has different media. Write the length or delay of a gap"
    )
    pieces = ("h",) if second_rate is None else ("g", "h")
    refusal(document(physical, "A", "D", via="duct/empty"), "missing-fact", detail, pieces)
    del physical["duct"]["physical"]
    refusal(document(physical, "A", "D", via="duct"), "missing-fact", detail, pieces)


def test_held_medium_keeps_measurements_and_needs_the_remainder_length() -> None:
    physical = {
        **{site: {} for site in ("A", "B", "D")},
        "k": span("A", "B", length=400, delay=2, delay_per_length=0.0034),
        "g": span("B", "D"),
        "duct": span(
            "A",
            "D",
            length=1000,
            segments=["k", "g"],
            physical={"fibre": {"delay_per_length": 0.0034}},
        ),
    }
    doc = document(physical, "A", "D", via="duct/fibre")
    # Keep the 2 ms measurement, then add 600 km at the fibre's coefficient.
    delays(doc, F(101, 25))
    physical["k"]["delay_per_length"] = 0.005
    refusal(doc, "missing-rule", "k: measured for another medium; state the delay of duct/fibre", ("k",))
    physical["k"]["delay_per_length"] = 0.0034
    del physical["k"]["length"]
    refusal(doc, "missing-fact", "k: write its length to find the remainder of duct", ("k",))


def test_held_medium_closes_gaps_inside_a_chain_segment() -> None:
    physical = {
        **{site: {} for site in ("A", "B", "C", "D", "E")},
        "k": glass("A", "B", length=400),
        "m": glass("B", "C", length=100),
        "x": glass("C", "E"),
        "y": span("E", "D", delay_per_length=0.004),
        "cable2": span("B", "D", length=600, segments=["m", "x", "y"], physical={"seg": {}}),
        "duct": span(
            "A",
            "D",
            segments=["k", "cable2/seg"],
            physical={"fibre": {"delay_per_length": 0.0034}},
        ),
    }
    delays(document(physical, "A", "D", via="duct/fibre"), F(17, 5))
    refusal(
        document(physical, "B", "D", via="cable2/seg"),
        "missing-fact",
        "x, y: the remainder of cable2 has different media. Write the length or delay of a gap",
        ("x", "y"),
    )
