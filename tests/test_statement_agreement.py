"""Agreement of repeated resolved statements and typed report values."""

from pathlib import Path
from typing import cast

import pytest
from _composition_inputs import compose_files, compose_records

from netlab_model import Place, Refused, build_model, read_model, write_model

_NETWORK: dict[str, object] = {"nodes": {"a": {}, "b": {}, "c": {}}}
_PHYSICAL: dict[str, object] = {"a": {}, "b": {}, "c": {}}
_DEMANDS = {
    "d": {"source": "a", "destination": "b", "rate": 1},
    "e": {"source": "a", "destination": "c", "rate": 1},
}


@pytest.mark.parametrize(
    ("path", "first", "equivalent", "conflict"),
    [
        (("network", "nodes", "a", "location"), "a", "/a", "b"),
        (("demands", "d", "source"), "a", "/a", "c"),
        (("demands", "d", "destination"), "b", "/b", "c"),
        (("questions", "q", "demands"), "d", "/d", "e"),
        (("physical", "p", "segments"), ["a", "b"], ["/a", "/b"], ["b", "a"]),
        (("physical", "p", "ends"), ["a", "b"], ["/a", "/b"], ["a", "c"]),
        (("failures", "f", "nodes"), ["a", "b"], ["/a", "/b"], ["a", "c"]),
        (("failures", "f", "physical"), "a", "/a", "b"),
    ],
)
def test_resolved_field_accepts_same_targets_and_refuses_disagreement(
    path: tuple[str, ...], first: object, equivalent: object, conflict: object, tmp_path: Path
) -> None:
    base: dict[str, object] = {
        "network": _NETWORK,
        "physical": {**_PHYSICAL, "p": {}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": _DEMANDS,
        "questions": {"q": {"type": "placement"}},
    }

    def statement(value: object) -> dict[str, object]:
        for field in reversed(path):
            value = {field: value}
        assert isinstance(value, dict)
        return cast(dict[str, object], value)

    if path[:2] == ("demands", "d"):
        base["demands"] = {**_DEMANDS, "d": {k: v for k, v in _DEMANDS["d"].items() if k != path[-1]}}
    if path == ("physical", "p", "segments"):
        base["physical"] = {
            "P": {},
            "M": {},
            "Q": {},
            "a": {"ends": ["P", "M"]},
            "b": {"ends": ["M", "Q"]},
            "p": {},
        }
    if path[0] == "failures":
        base["failures"] = {"f": {"any": "all"}}
    a, b = statement(first), statement(equivalent)
    original = compose_records(base, a)
    model = compose_records(base, a, b)
    assert compose_records(base, b, a) == model == original == compose_records(base, b)
    location = tmp_path / "written.yaml"
    location.write_text(write_model(model))
    assert read_model(location) == model
    different = statement(conflict)
    for earlier, later in [(a, different), (different, a)]:
        with pytest.raises(Refused) as error:
            compose_records(base, earlier, later)
        (refusal,) = error.value.refusals
        assert refusal.rule == "stated-twice"
        assert refusal.places == (
            Place("<records#2>", key_path=path),
            Place("<records#3>", key_path=path),
        )


def test_link_end_values_keep_their_own_file_and_operand_mark(tmp_path: Path) -> None:
    network = tmp_path / "network.yaml"
    network.write_text("network: {nodes: {a: {}, b: {}}, links: {w: {capacity: 5}}}\n")
    ends = tmp_path / "ends.yaml"
    ends.write_text("network: {links: {w: {ends: [b, a]}}}\n")
    model = compose_files([network, ends])
    written = ends.read_text()
    for field in ("end_a", "end_b"):
        mark = written.index("[b, a]") + (5 if field == "end_a" else 2)
        column = model.links.column(field)
        assert column.decode([0]) == [field[-1]]
        place = model.place(int(column.place[0]))
        assert (place.source, place.line, place.column) == (str(ends), 1, mark)


def test_free_list_equality_keeps_written_order() -> None:
    first = build_model({"domains": {"d": {"attrs.nodes": ["a", "b"]}}})
    second = build_model({"domains": {"d": {"attrs.nodes": ["b", "a"]}}})
    assert first != second


def test_equality_understands_result_next_hops_and_expansion_agreement() -> None:
    assert build_model(
        {"results": {"r": {"forwarding": [{"next_hops": [{"link": "a"}, {"link": "b"}]}]}}}
    ) == build_model({"results": {"r": {"forwarding": [{"next_hops": [{"link": "b"}, {"link": "a"}]}]}}})
    a = {"physical": {"p": {"expand": {"vars": [{"s": ["a", "b"]}]}}}}
    b = {"physical": {"p": {"expand": {"vars": [{"s": ["b", "a"]}]}}}}
    for first, second in ((a, b), (b, a)):
        with pytest.raises(Refused) as error:
            compose_records(first, second)
        (issue,) = error.value.refusals
        assert issue.rule == "missing-rule"
        assert issue.places == tuple(
            Place(f"<records#{i}>", key_path=("physical", "p", "expand")) for i in (1, 2)
        )


def test_conflict_in_an_overlay_does_not_erase_unaffected_members() -> None:
    declarations: dict[str, object] = {
        "network": _NETWORK,
        "demands": {
            "m": {
                "expand": {
                    "mode": "zip",
                    "vars": [{"s": ["north", "north", "south"]}, {"n": ["a", "b", "a"]}],
                },
                "source": "a",
                "destination": "b",
            },
            "m[north][*]": {"rate": 5},
        },
    }
    clean = compose_records(
        declarations,
        {"demands": {"m[south][a]": {"rate": 6}}},
    )
    assert clean.demands.address(range(3)) == ["m[north][a]", "m[north][b]", "m[south][a]"]
    assert clean.demands.column("rate").decode(range(3)) == [5, 5, 6]
    with pytest.raises(Refused) as error:
        compose_records(declarations, {"demands": {"m[*][a]": {"rate": 6}}})
    assert [(failure.rule, failure.elements) for failure in error.value.refusals] == [
        ("stated-twice", ("m[north][a]",))
    ]


def test_question_bound_agrees_and_rejects_a_different_statement() -> None:
    first = {"questions": {"r": {"type": "placement", "max_loss": 0}}}
    same = compose_records(first, first)
    assert same.questions.column("max_loss").decode([0]) == [0]
    with pytest.raises(Refused) as error:
        compose_records(first, first, {"questions": {"r": {"max_loss": 1}}})
    (refusal,) = error.value.refusals
    assert refusal.rule == "stated-twice"
    assert [p.source for p in refusal.places] == ["<records#1>", "<records#3>"]


def test_domain_selection_compares_targets_without_erasing_its_form() -> None:
    base = {"network": _NETWORK}
    first = compose_records(base, {"domains": {"d": {"nodes": "a"}}})
    assert compose_records(base, {"domains": {"d": {"nodes": ["/a"]}}}) == first
    assert compose_records(base, {"domains": {"d": {"nodes": {"nodes": "a", "match": {}}}}}) != first


def test_bound_reference_identity_uses_declaring_addresses_in_either_order() -> None:
    def document(values: list[str]) -> dict[str, object]:
        return {
            "network": {"nodes": {"d": {"expand": {"vars": [{"s": values}]}, "location": "$s"}}},
            "physical": {"east": {}, "west": {}},
        }

    first = build_model(document(["east", "west"]))
    second = build_model(document(["west", "east"]))
    assert first.nodes.column("location").decode([0, 1]) == ["east", "west"]
    assert second.nodes.column("location").decode([0, 1]) == ["east", "west"]
    assert first != second


def test_deduplicated_wire_uses_whole_ends_mark_for_ambiguous_assignment(tmp_path: Path) -> None:
    path = tmp_path / "overlap.yaml"
    path.write_text(
        "network:\n  nodes: {a: {}, b: {}}\n  links:\n"
        "    w:\n      ends:\n        - [a, b]\n        - [b, a]\n      capacity: 10\n"
    )
    model = read_model(path)
    assert len(model.links) == 1 and model.links.identity(0) == "w (a, b)"
    mark = Place(str(path), 6, 9, ("network", "links", "w", "ends"))
    assert all(model.place(int(model.links.column(field).place[0])) == mark for field in ("end_a", "end_b"))
