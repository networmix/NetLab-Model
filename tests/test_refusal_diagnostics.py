"""Refusal diagnostics and dependencies on the receiving field."""

from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
import yaml
from _composition_inputs import compose_records

from netlab_model import (
    Index,
    Place,
    RecordValue,
    Refusal,
    Refused,
    ask,
    build_model,
    question_order,
    read_document,
    read_model,
    write_model,
)
from netlab_model._columns import relation


def test_wide_coordinate_and_nested_conflict_display() -> None:
    huge = 10**4500
    model = build_model({"physical": {"p": {"expand": {"vars": [{"i": [huge]}]}}}})
    assert model.physical.rows(model.physical.address([0])).tolist() == [0]
    with pytest.raises(Refused) as error:
        compose_records(
            {"physical": {"p": {"attrs.tags": [huge]}}},
            {"physical": {"p": {"attrs.tags": [huge + 1]}}},
        )
    (refusal,) = error.value.refusals
    assert refusal.rule == "stated-twice"
    assert len(refusal.places) == 2


def test_bound_count_refuses_a_whole_value_binding() -> None:
    with pytest.raises(Refused) as error:
        build_model({"physical": {"p": {"expand": {"vars": [{"n": [2]}]}, "count": "$n"}}})
    (refusal,) = error.value.refusals
    assert refusal.rule == "binding-not-allowed"
    assert refusal.places[0].key_path == ("physical", "p", "count")


def test_merge_key_text_names_the_forbidden_form(tmp_path: Path) -> None:
    source = tmp_path / "merge.yaml"
    source.write_text("network: {nodes: {a: {<<: {attrs: {x: 1}}}}}\n")
    with pytest.raises(Refused) as error:
        read_model(source)
    (refusal,) = error.value.refusals
    assert refusal.rule == "merge-key"
    assert refusal.missing_rule is None and "has no rule" not in refusal.message


def test_disagreeing_locations_name_the_node() -> None:
    with pytest.raises(Refused) as error:
        compose_records(
            {"physical": {"east": {}, "west": {}}, "network": {"nodes": {"N": {"location": "east"}}}},
            {"network": {"nodes": {"N": {"location": "west"}}}},
        )
    (refusal,) = error.value.refusals
    assert refusal.elements == ("N",)


@pytest.mark.parametrize(
    ("value", "rule", "advice"),
    [
        *(
            (value, "type", "Write the number as YAML 1.2 reads it")
            # YAML 1.1 numbers that YAML 1.2 reads as text, and the reverse; a number tag keeps the check.
            for value in (
                "1e3",
                "1.0e3",
                "1e+6",
                "1_000",
                "012",
                "1.0_2",
                "0x1_0",
                "+0x10",
                "+.5e3",
                "!!int 012",
            )
        ),
        *(
            (
                value,
                "type",
                f"a plain scalar YAML 1.2 reads as a number and PyYAML as text: {value!r}. {advice}",
            )
            # The published YAML 1.1 grammar reads these as numbers too; PyYAML reads them as text.
            for value, advice in (
                ("+.5", "Write `0.5`, or quote it for text"),
                ("-.5", "Write `-0.5`, or quote it for text"),
                ("+.5e+3", "Write `0.5e+3`, or quote it for text"),
            )
        ),
        *(
            (value, "type", "Write `true` or `false`, or quote it for text")
            for value in ("yes", "no", "on", "off")
        ),
        ("2026-01-01", "unquoted-date", "Quote it for text"),
        ("null", "null", "leave the key out"),
        ("", "null", "leave the key out"),
    ],
)
def test_ambiguous_yaml_values_say_what_to_write(tmp_path: Path, value: str, rule: str, advice: str) -> None:
    path = tmp_path / "model.yaml"
    path.write_text(f"network: {{nodes: {{n: {{attrs: {{value: {value}}}}}}}}}\n")
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == rule
    assert advice in issue.message
    assert issue.places[0].key_path == ("network", "nodes", "n", "attrs", "value")
    with pytest.raises(Refused) as read:
        read_document(path.read_bytes(), name=str(path))
    assert read.value.refusals == error.value.refusals


@pytest.mark.parametrize(
    ("start", "end"), [("'", "'"), ('"', '"'), ("!!str ", "")], ids=["single", "double", "tag"]
)
@pytest.mark.parametrize("value", ["1.0_2", "0x1_0", "+0x10", "+.5", "1_000", "42", "0x10", "1.5", "1e3"])
def test_a_quoted_or_tagged_number_spelling_is_text(tmp_path: Path, value: str, start: str, end: str) -> None:
    path = tmp_path / "model.yaml"
    path.write_text(f"network: {{nodes: {{n: {{attrs: {{value: {start}{value}{end}}}}}}}}}\n")
    assert read_document(path.read_bytes(), name=str(path)).data() == {
        "network": {"nodes": {"n": {"attrs": {"value": value}}}}
    }
    model = read_model(path)
    assert model.nodes.column("attrs.value").decode([0]) == [value]
    # The writer quotes the text again, so the written model reads.
    again = tmp_path / "again.yaml"
    again.write_text(write_model(model))
    assert read_model(again).nodes.column("attrs.value").decode([0]) == [value]


def test_a_numeric_yaml_name_says_to_quote_the_key(tmp_path: Path) -> None:
    path = tmp_path / "model.yaml"
    path.write_text("network: {nodes: {n: {attrs: {10: value}}}}\n")
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "invalid-name"
    assert issue.message.endswith("Quote the key")
    assert issue.places[0].key_path == ("network", "nodes", "n", "attrs", 10)


@pytest.mark.parametrize("tail", ["   }}}}", "    , neighbor: 3}}}}", " # : not an indicator\n }}}}"])
def test_omitted_flow_value_points_after_its_colon(tmp_path: Path, tail: str) -> None:
    path = tmp_path / "model.yaml"
    prefix = "network: {nodes: {n: {attrs: {🌐:"
    path.write_text(prefix + tail, encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "null"
    assert issue.message == "null states nothing: leave the key out"
    assert issue.places == (Place(str(path), 1, len(prefix) + 1, ("network", "nodes", "n", "attrs", "🌐")),)


def test_bare_non_specific_tag_keeps_implicit_null(tmp_path: Path) -> None:
    path = tmp_path / "model.yaml"
    prefix = "network: {nodes: {n: {attrs: {tagged: "
    path.write_text(prefix + "! }}}}", encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "null"
    assert issue.places == (
        Place(str(path), 1, len(prefix) + 1, ("network", "nodes", "n", "attrs", "tagged")),
    )


@pytest.mark.parametrize("family_parameter", [False, True])
def test_member_conflict_explains_blueprint_parameters(
    family_parameter: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    family: dict[str, object] = {"count": 4, "blueprint": "Leaf"}
    conflict = "conflicting statements for hardware.component: 'X' and 'Y'"
    if family_parameter:
        blueprint = {"params": {"hardware.component": "X"}}
        family["params"] = {"hardware.component": "X"}
        member = {"params": {"hardware.component": "Y"}}
        expected = (
            conflict + "; a member may not state its family's params differently: "
            "write it on the family, or split the family; or give the family's value "
            "as `Leaf`'s parameter default and the member its own `params`."
        )
    else:
        blueprint = {"hardware": {"component": "X"}}
        member = {"hardware": {"component": "Y"}}
        expected = (
            conflict + ". A member changes its blueprint's value through a parameter: "
            "move `hardware.component` from `Leaf`'s body to its `params` "
            "and give 'leaf[3]' its own `params`."
        )
    document: dict[str, object] = {
        "components": {"X": {}, "Y": {}},
        "blueprints": {"Leaf": blueprint},
        "network": {"nodes": {"leaf": family, "leaf[3]": member}},
    }
    path = tmp_path / "conflict.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    with pytest.raises(Refused) as written:
        read_model(path)
    with monkeypatch.context() as without_extension, pytest.raises(Refused) as built:
        without_extension.setattr(yaml, "__with_libyaml__", False)
        build_model(document)
    for error in (written, built):
        (issue,) = error.value.refusals
        assert issue.rule == "stated-twice"
        assert issue.message == expected
        assert any(place.key_path[:3] == ("network", "nodes", "leaf[3]") for place in issue.places)

    family.pop("params", None)
    model = build_model(
        {
            "components": {"X": {}, "Y": {}},
            "blueprints": {"Leaf": {"params": {"hardware.component": "X"}}},
            "network": {"nodes": {"leaf": family, "leaf[3]": {"params": {"hardware.component": "Y"}}}},
        }
    )
    assert model.nodes.column("hardware.component").decode(model.nodes.rows(["leaf"])) == ["X", "X", "Y", "X"]


@pytest.mark.parametrize("field", ["cost", "volume", "preset", "model"])
def test_unknown_link_and_demand_fields_are_ordinary_refusals(field: str) -> None:
    nodes: dict[str, object] = {"a": {}, "b": {}}
    if field == "cost":
        document = {
            "network": {"nodes": nodes, "links": {"l": {"ends": ["a", "b"], "capacity": 10, field: 2}}},
        }
        expected = ("network", "links", "l", field)
        message = f"link 'l': undeclared field {field!r}"
    else:
        document = {
            "network": {"nodes": nodes},
            "demands": {"d": {"source": "a", "destination": "b", "rate": 1, field: 2}},
        }
        expected = ("demands", "d", field)
        message = f"demand 'd': undeclared field {field!r}"
        if field == "model":
            message += ". Did you mean 'mode'?"
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "unknown-key"
    assert issue.message == message
    assert [spot.key_path for spot in issue.places] == [expected]


def test_recursive_producer_record_says_to_copy_the_shared_part() -> None:
    cyclic: dict[str, object] = {}
    cyclic["network"] = cyclic
    with pytest.raises(Refused) as error:
        build_model(cyclic)
    (issue,) = error.value.refusals
    assert issue.rule == "recursive-record"
    assert issue.message == "recursive record: a producer document contains itself here; copy the shared part"
    assert [spot.key_path for spot in issue.places] == [("network",)]
    shared: dict[str, object] = {"attrs": {"kind": "device"}}
    model = build_model({"network": {"nodes": {"a": shared, "b": shared.copy()}}})
    assert model.nodes.column("attrs.kind").decode([0, 1]) == ["device", "device"]


@pytest.mark.parametrize(
    ("record", "field", "value", "rule", "message"),
    [
        ("links", "capacity", "x", "type", "parameter capacity must be a finite number"),
        (
            "demands",
            "priority",
            1.5,
            "missing-rule",
            "parameter priority: a priority that is not whole (1.5)",
        ),
    ],
)
def test_parameter_refusal_names_its_field_once(
    record: str, field: str, value: object, rule: str, message: str
) -> None:
    instance = {"blueprint": "B", "params": {field: value}}
    nodes: dict[str, object] = {"a": {}, "b": {}}
    doc: dict[str, object] = {"blueprints": {"B": {"params": {field: 1}}}, "network": {"nodes": nodes}}
    if record == "links":
        doc["network"] = {"nodes": nodes, "links": {"w": {**instance, "ends": ["a", "b"]}}}
        place = ("network", "links", "w", "params", field)
    else:
        doc["demands"] = {"w": {**instance, "source": "a", "destination": "b", "rate": 1}}
        place = ("demands", "w", "params", field)
    with pytest.raises(Refused) as error:
        build_model(doc)
    (issue,) = error.value.refusals
    assert issue.rule == rule
    assert issue.message == message
    assert issue.places[0].key_path == place


def test_relative_link_refusal_shows_the_root_spelling(tmp_path: Path) -> None:
    template = """network:
  links: {w: {ends: [a, b], capacity: 1, attrs.tag: blue}}
  nodes:
    a: {}
    b: {}
    n: {nodes: {d: {expand: {vars: [{v: {links: LINK, group_by: attrs.tag}}]}}}}
"""
    path = tmp_path / "model.yaml"
    path.write_text(template.replace("LINK", "w"))
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "name-does-not-resolve"
    assert issue.message == (
        "'w' names no record under 'n': a relative name reads from its holder; "
        "write '/w' for a record at the root"
    )
    assert issue.places[0].key_path == (
        "network",
        "nodes",
        "n",
        "nodes",
        "d",
        "expand",
        "vars",
        Index(0),
        "v",
        "links",
    )
    path.write_text(template.replace("LINK", "/w"))
    assert "n/d[blue]" in read_model(path).nodes.addresses


def test_stated_chain_length_disagreement_says_how_to_use_the_sum() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "physical": {
                    "a": {},
                    "b": {},
                    "s": {"ends": ["a", "b"], "length": 3},
                    "p": {"segments": ["s"], "length": 4},
                }
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "rule-refused"
    assert "Leave out the chain's length" in issue.message
    assert issue.places[0].key_path == ("physical", "p", "length")


def test_counting_a_family_with_a_column_suggests_coordinates() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {
                    "nodes": {"a": {"count": 2, "expand": {"vars": [{"color": ["blue"]}]}}, "b": {}},
                    "links": {"l": {"capacity": 1, "ends": ["a[group 1 of size 2]", "b"]}},
                }
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "missing-rule"
    assert issue.missing_rule == "counting over a family with a column and a count"
    assert "name the members by their coordinates" in issue.message


_FLOW = """\
network:
  nodes: {a: {}, b: {}}
questions:
  first:
    type: max_flow
    source: a
    destination: b
  second: {type: max_flow, source: b, destination: a}
"""


def test_ambiguous_question_address_points_to_the_matching_declarations(tmp_path: Path) -> None:
    path = tmp_path / "questions.yaml"
    lines = _FLOW.splitlines(keepends=True)
    text = "".join((*lines[:3], lines[-1], *lines[3:-1]))
    path.write_text(text)
    records = cast(dict[str, object], yaml.safe_load(text))
    for model, places in (
        (
            read_model(path),
            (
                Place(str(path), 4, 11, ("questions", "second")),
                Place(str(path), 6, 5, ("questions", "first")),
            ),
        ),
        (build_model(records), ()),
    ):
        assert question_order(model, ("first",)) == ("first",)
        with pytest.raises(Refused) as exc:
            question_order(model, ("**",))
        assert exc.value.refusals == (
            Refusal("invalid-question", "question address '**' must name one row", places, ("**",)),
        )
    path.write_text("network: {nodes: {a: {}}}\n")
    with pytest.raises(Refused) as exc:
        question_order(read_model(path), ("**",))
    assert exc.value.refusals == (
        Refusal("invalid-question", "question address '**' must name one row", elements=("**",)),
    )


def test_empty_flow_request_end_points_to_its_selector(tmp_path: Path) -> None:
    path = tmp_path / "flow.yaml"
    path.write_text(_FLOW.replace("  second: {type: max_flow, source: b, destination: a}\n", ""))
    records = cast(dict[str, object], yaml.safe_load(path.read_text()))
    for model, places in (
        (read_model(path), (Place(str(path), 6, 13, ("questions", "first", "source")),)),
        (build_model(records), ()),
    ):
        flows = ask(model, "first").flows
        assert flows is not None
        assert model.nodes.address(flows.source) == ["a"]
        # A normal read refuses an empty selection. Exercise the request guard with
        # that resolved roster empty but its actual authored place intact.
        source = model.questions.relation("source")
        empty = relation(((),), (source.pool[int(source.places[0])],), "nodes")
        questions = model.questions._with_fields(relations={"source": empty})  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(Refused) as exc:
            object.__setattr__(model, "questions", questions)
            ask(model, "first")
        assert exc.value.refusals == (
            Refusal(
                "missing-rule",
                "question 'first': select a leaf for source",
                places,
                ("first",),
                "select a leaf for source",
            ),
        )


_MAINTENANCE = """\
units: {resolution: 1}
network:
  nodes: {a: {}, b: {}, c: {}}
  links:
    ab: {ends: [a, b], capacity: 10}
    bc: {ends: [b, c], capacity: 10}
    ac: {ends: [a, c], capacity: 10}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}, drain: {hard: exclude}}
maintenance:
  work: {select: {nodes: a}, phases: [{drain: hard}]}
questions:
  flow:
    type: max_flow
    source: a
    destination: b
    maintenance:
      - work
      - missing
"""


def test_unknown_maintenance_record_points_to_the_second_operand(tmp_path: Path) -> None:
    path = tmp_path / "maintenance.yaml"
    path.write_text(_MAINTENANCE)
    item = ("questions", "flow", "maintenance", Index(1))
    for model, places in (
        (read_model(path), (Place(str(path), 19, 9, item),)),
        (
            build_model(cast(dict[str, object], yaml.safe_load(_MAINTENANCE))),
            (Place("<records#1>", key_path=item),),
        ),
    ):
        with pytest.raises(Refused) as exc:
            ask(model, "flow")
        assert exc.value.refusals == (
            Refusal("name-does-not-resolve", "address: 'missing' names no record", places, ("missing",)),
        )
    path.write_text(_MAINTENANCE.replace("      - missing\n", ""))
    assert ask(read_model(path), "flow").states[-1].tasks == (("work", "nodes", "a"),)


def test_maintenance_says_which_variable_supplied_a_wrong_name(tmp_path: Path) -> None:
    path = tmp_path / "maintenance.yaml"
    text = _MAINTENANCE.replace(
        "  work: {select: {nodes: a}, phases: [{drain: hard}]}",
        "  work: {select: {nodes: a}, phases: [{drain: hard}]}\n"
        "  other: {select: {nodes: b}, phases: [{drain: hard}]}",
    ).replace("      - work\n      - missing", "      - $first\n      - $job")
    path.write_text(text + "vars: {job: other, first: work}\n")
    assert ask(read_model(path), "flow").states[-1].tasks == (
        ("other", "nodes", "b"),
        ("work", "nodes", "a"),
    )
    with pytest.raises(Refused) as exc:
        ask(read_model(path).with_vars({"job": "missing"}), "flow")
    message = "address: 'missing' names no record. Read $job ('missing' from vars)"
    expected = Refusal("name-does-not-resolve", message, elements=("missing",))
    replaced = replace(expected, message=f"with_vars value for $job: {message}", with_vars=("job",))
    assert exc.value.refusals == (replaced,)

    path.write_text(text + "vars: {job: missing, first: work}\n")
    point = Place(str(path), 20, 9, ("questions", "flow", "maintenance", Index(1)))
    for model in (read_model(path), read_model(path).with_vars({"first": "other"})):
        with pytest.raises(Refused) as exc:
            ask(model, "flow")
        assert exc.value.refusals == (replace(expected, places=(point,)),)

    text = text.replace("maintenance:\n      - $first\n      - $job", "maintenance: $jobs")
    path.write_text(text + "vars: {jobs: [work, other]}\n")
    with pytest.raises(Refused) as exc:
        ask(read_model(path).with_vars({"jobs": ["work", "missing"]}), "flow")
    (issue,) = exc.value.refusals
    assert (issue.with_vars, issue.places, issue.elements) == (("jobs",), (), ("missing",))


@pytest.mark.parametrize("assignments", ["location: 'room[$k]'", "location: 'room[$k]', attrs.tag: checked"])
def test_rule_selector_typo_points_to_the_selector(tmp_path: Path, assignments: str) -> None:
    path = tmp_path / "selector.yaml"
    text = f"""\
physical: {{room: {{count: 2}}}}
network: {{nodes: {{dev: {{count: 2}}}}}}
rules:
  - nodes: 'absent[$k]'
    set: {{{assignments}}}
"""
    path.write_text(text)
    with pytest.raises(Refused) as exc:
        read_model(path)
    assert exc.value.refusals == (
        Refusal(
            "name-does-not-resolve",
            "address: 'absent' names no record",
            (Place(str(path), 4, 12, ("rules", Index(0), "nodes")),),
            ("absent",),
        ),
    )

    path.write_text(text.replace("absent", "dev"))
    model = read_model(path)
    assert model.nodes.column("location").decode(model.nodes.rows(("dev",))) == ["room[1]", "room[2]"]


def test_timed_maintenance_uses_the_second_operand_and_its_override_origin(tmp_path: Path) -> None:
    path = tmp_path / "timed.yaml"
    text = """\
network:
  nodes: {A: {}, B: {}}
  links: {ab: {ends: [A, B], capacity: 10}}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}, drain: {hard: exclude}}
demands:
  d: {source: A, destination: B, rate: 1}
maintenance:
  good: {select: {nodes: A}, phases: [{drain: hard}], duration: 1}
questions:
  q:
    type: loss_over_time
    demands: d
    maintenance:
      - good
      - missing
    horizon: 10
"""
    path.write_text(text)
    with pytest.raises(Refused) as missing:
        ask(read_model(path), "q")
    point = Place(str(path), 16, 9, ("questions", "q", "maintenance", Index(1)))
    expected = Refusal("name-does-not-resolve", "address: 'missing' names no record", elements=("missing",))
    assert missing.value.refusals == (replace(expected, places=(point,)),)

    path.write_text(
        text.replace(
            "questions:\n",
            "  other: {select: {nodes: B}, phases: [{drain: hard}], duration: 1}\nquestions:\n",
        ).replace("      - missing", "      - $job")
        + "vars: {job: other}\n"
    )
    model = read_model(path)
    assert ask(model, "q").model is model
    with pytest.raises(Refused) as override:
        ask(model.with_vars({"job": "missing"}), "q")
    message = f"with_vars value for $job: {expected.message}. Read $job ('missing' from vars)"
    assert override.value.refusals == (replace(expected, message=message, with_vars=("job",)),)


def test_suggestions_use_only_fields_writable_in_that_position() -> None:
    link = {"ends": ["a", "b"], "forward": True}
    document: dict[str, RecordValue] = {"network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": link}}}
    with pytest.raises(Refused) as error:
        build_model(document)
    assert error.value.refusals[0].args == {"name": "forward"}

    del link["forward"]
    document["rules"] = [{"links": "**", "set": {"capacity": 10}, "counnt": 1}]
    with pytest.raises(Refused) as error:
        build_model(document)
    assert error.value.refusals[0].args == {"name": "counnt"}

    document["rules"] = [{"links": "**", "set": {"capcity": 10}}]
    with pytest.raises(Refused) as error:
        build_model(document)
    assert error.value.refusals[0].args == {"name": "capcity", "suggestion": "capacity"}


_FAMILY = {
    "network": {
        "nodes": {"a": {}, "b": {}, "z": {"count": 50, "attrs": {"q": 1}}},
        "links": {"l": {"count": 50, "ends": ["a", "b"], "capacity": 1}},
    }
}
_DEMAND = {"count": 50, "source": "a", "destination": "b", "rate": 1}
_LABELS = {"nodes": "**", "group_by": "attrs.missing"}


@pytest.mark.parametrize(
    ("sections", "messages"),
    [
        (
            {"rules": [{"nodes": "z", "set": {"attrs.q": 2}}]},
            ["z[1]: conflicting statements for attrs.q: 1 and 2"],
        ),
        (
            {"rules": [{"nodes": "z", "set": {"attrs.q.r": 2}}]},
            ["z[1]: attrs.q is stated both as a value and as a map"],
        ),
        (
            {
                "demands": {"d": {**_DEMAND, "priority": 1}},
                "rules": [{"demands": "**", "set": {"priority": 2}}],
            },
            ["d[1]: conflicting statements for priority: 1 and 2"],
        ),
        (
            {"demands": {"d": {**_DEMAND, "source": _LABELS}}},
            [
                "demand end leaf 'a' has no 'attrs.missing'; write the label or filter the leaf",
                "demand 'd[1]': write mode: pairwise or mode: combine for several leaves",
            ],
        ),
        ({"rules": [{"links": "l", "set": {"via": "missing"}}]}, ["address: 'missing' names no record"]),
        (
            {"domains": {"n": {"count": 50, "nodes": "**", "forwarding": {"routing": "shortest_paths"}}}},
            ["routing domain 'n[1]' is wholly inside 'n[2]'"],
        ),
    ],
)
def test_one_fault_of_a_family_is_refused_once(sections: dict[str, RecordValue], messages: list[str]) -> None:
    with pytest.raises(Refused) as error:
        build_model({**_FAMILY, **sections})
    assert [issue.message for issue in error.value.refusals] == messages


def test_faults_of_different_records_stay_apart() -> None:
    nodes = {name: {"attrs": {"q": value}} for name, value in (("a", 1), ("b", 1), ("c", 3))}
    with pytest.raises(Refused) as error:
        build_model({"network": {"nodes": nodes}, "rules": [{"nodes": "**", "set": {"attrs.q": 2}}]})
    assert [issue.elements for issue in error.value.refusals] == [("a",), ("b",), ("c",)]


def test_links_that_read_one_wrong_carrier_are_named_together() -> None:
    places: dict[str, RecordValue] = {name: {} for name in "PQR"}
    links = {name: {"ends": ["a", "b"]} for name in ("one", "two")}
    with pytest.raises(Refused) as error:
        build_model(
            {
                "physical": {**places, "fibre": {"ends": ["P", "R"]}},
                "network": {"nodes": {"a": {"location": "P"}, "b": {"location": "Q"}}, "links": links},
                "rules": [{"links": "**", "set": {"via": "fibre"}}],
            }
        )
    (issue,) = error.value.refusals
    assert "outside carrier fibre" in issue.message and issue.elements == ("one (a, b)", "two (a, b)")
