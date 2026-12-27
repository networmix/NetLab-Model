"""Named declarations stay written while their values reach the solver."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import cast

import pytest
import yaml

from netlab_model import (
    ActionTargets,
    Index,
    Model,
    Place,
    PlanState,
    Refusal,
    Refused,
    Stated,
    ask,
    build_model,
    load_model,
    model_document,
    read_document,
    read_model,
    save_model,
    write_model,
)

_MODEL = """\
network:
  nodes: {s: {}, t: {}}
  links: {st: {ends: [s, t], capacity: 10, metric: 1}}
domains:
  left: {nodes: s, forwarding: {routing: shortest_paths}, drain: {soft: {metric: AMOUNT}}}
  right: {nodes: t, forwarding: {routing: shortest_paths}, drain: {soft: {metric: AMOUNT}}}
demands:
  d: {source: s, destination: t, rate: 10}
maintenance:
  work: {select: {nodes: [s, t]}, phases: [{drain: soft}]}
questions:
  fit: {type: placement, demands: d, maintenance: [work]}
"""
_VARIANT = _MODEL.replace("AMOUNT", "$max-metric")
_DEFINITIONS = "vars: {max-metric: 16777214}\n"


def _records(text: str) -> Mapping[str, object]:
    return cast(Mapping[str, object], yaml.safe_load(text))


def _read(directory: Path, text: str, *libraries: Path) -> Model:
    path = directory / "model.yaml"
    path.write_text(text, encoding="utf-8")
    return read_model(path, libraries)


def _literal_states(amount: int) -> tuple[PlanState, ...]:
    left = ("work", "nodes", "s")
    right = ("work", "nodes", "t")
    # st is the only link. s and t are rows 0 and 1. Its metric 1
    # gains the drain policy of the sender on each drained direction. Each
    # drained node also gains the same prefix metric on its own address.
    a = (0, 0, 1 + amount)
    b = (0, 1, 1 + amount)
    return (
        PlanState(),
        PlanState(tasks=(left,), metric=(a,), prefix_metric=((0, amount),), soft=ActionTargets(nodes=(0,))),
        PlanState(tasks=(right,), metric=(b,), prefix_metric=((1, amount),), soft=ActionTargets(nodes=(1,))),
        PlanState(
            tasks=(left, right),
            metric=(a, b),
            prefix_metric=((0, amount), (1, amount)),
            soft=ActionTargets(nodes=(0, 1)),
        ),
    )


def test_two_domains_read_the_metric_and_the_writer_keeps_it(tmp_path: Path) -> None:
    model = _read(tmp_path, _DEFINITIONS + _VARIANT)
    literal = build_model(_records(_MODEL.replace("AMOUNT", "16777214")))
    named_request, literal_request = ask(model, "fit"), ask(literal, "fit")
    assert named_request != literal_request  # The written declarations differ by design.
    assert named_request.states == literal_request.states == _literal_states(16_777_214)
    for request in (named_request, literal_request):
        network, demands = request.network, request.demands
        assert request.solver == "netgraph" and request.scale == 1
        assert (network.link_rows.tolist(), network.a.tolist(), network.b.tolist()) == ([0], [0], [1])
        assert network.metric.from_a.decode([0]) == network.metric.from_b.decode([0]) == [1]
        assert network.capacity.from_a.decode([0]) == network.capacity.from_b.decode([0]) == [10]
        assert demands.source.targets_at(0).tolist() == [0]
        assert demands.destination.targets_at(0).tolist() == [1]
        assert demands.rate.decode([0]) == [10]
        assert [study.state for study in request.studies] == [0, 1, 2, 3]
        assert [(forward.domain, forward.routing) for forward in request.forwarding_models] == [
            (0, "shortest_paths")
        ]
    built_request = ask(build_model(_records(_DEFINITIONS + _VARIANT)), "fit")
    assert built_request == named_request
    assert built_request.states == _literal_states(16_777_214)

    first = write_model(model).encode()
    assert first.startswith(b"vars:\n  max-metric: 16777214\n")
    assert first.count(b"metric: $max-metric\n") == 2
    reread = _read(tmp_path, first.decode())
    assert reread == model
    assert write_model(reread).encode() == first
    assert ask(reread, "fit").states == _literal_states(16_777_214)


def test_library_values_and_variants_use_the_saved_input(tmp_path: Path) -> None:
    library = tmp_path / "library.yaml"
    library.write_text(_DEFINITIONS, encoding="utf-8")
    read = _read(tmp_path, _VARIANT, library)
    built = build_model(_records(_VARIANT), libraries=[_records(_DEFINITIONS)])
    assert ask(read, "fit") == ask(built, "fit")

    saved = tmp_path / "saved.nlm"
    save_model(read, saved)
    library.unlink()
    for model in (read, built, load_model(saved)):
        assert ask(model, "fit").states == _literal_states(16_777_214)
        variant = model.with_vars({"max-metric": 42})
        assert ask(variant, "fit").states == _literal_states(42)
        assert ask(variant.with_vars({"max-metric": 0}), "fit").states == _literal_states(0)
        assert ask(model, "fit").states == _literal_states(16_777_214)
        written = write_model(variant)
        assert written.count("metric: $max-metric\n") == 2
        assert _records(written)["vars"] == {"max-metric": 42}
        assert write_model(_read(tmp_path, written)) == written
        with pytest.raises(Refused, match=r"no vars definition for \$other") as unknown:
            model.with_vars({"other": 1})
        assert unknown.value.refusals[0].rule == "unbound-variable"


@pytest.mark.parametrize("library_only", [False, True])
def test_equal_definitions_in_distinct_files_are_refused(tmp_path: Path, library_only: bool) -> None:
    library = tmp_path / "library.yaml"
    library.write_text(_DEFINITIONS, encoding="utf-8")
    second = tmp_path / "second.yaml"
    second.write_text(_DEFINITIONS, encoding="utf-8")
    with pytest.raises(Refused) as caught:
        if library_only:
            _read(tmp_path, _VARIANT, library, second)
        else:
            _read(tmp_path, _DEFINITIONS + _VARIANT, library)
    (issue,) = caught.value.refusals
    assert issue.rule == "stated-twice"
    assert issue.message == "vars.max-metric is defined in several files"
    assert [Path(place.source).name for place in issue.places] == (
        ["library.yaml", "second.yaml"] if library_only else ["model.yaml", "library.yaml"]
    )
    assert [place.key_path for place in issue.places] == [("vars", "max-metric")] * 2


@pytest.mark.parametrize(
    ("physical", "definition"),
    [
        (
            {"p": {"expand": {"vars": [{"k": [1, 2]}]}, "length": "$k"}},
            ("physical", "p", "expand", "vars", Index(0), "k"),
        ),
        ({"p": {"count": 2}, "p[$k]": {"attrs.mark": True}}, ("physical", "p[$k]")),
    ],
)
def test_a_local_binding_cannot_also_name_a_named_value(
    physical: Mapping[str, object],
    definition: tuple[str | Index, ...],
) -> None:
    assert build_model({"physical": physical}).physical.address([0, 1]) == ["p[1]", "p[2]"]
    with pytest.raises(Refused) as caught:
        build_model({"vars": {"k": 2}, "physical": physical})
    (issue,) = caught.value.refusals
    assert issue.rule == "binding-conflict"
    assert "$k" in issue.message and "vars" in issue.message
    assert {place.key_path for place in issue.places} == {("vars", "k"), definition}


@pytest.mark.parametrize(("value", "name"), [(2, "spine[2]"), ("west", "spine[west]")])
def test_a_pattern_can_read_a_number_or_text(value: int | str, name: str) -> None:
    doc = {
        "vars": {"k": value, "capacity-k": value, "name": "other", "cap": 10},
        "network": {
            "nodes": {"spine": {"expand": {"vars": [{"axis": [1, 2, "west"]}]}}, "other": {}},
            "links": {
                "w": {"ends": ["spine[$k]", "$name"], "capacity": {"spine[$capacity-k]": "$cap", "other": 20}}
            },
        },
    }
    model = build_model(doc)
    ends = model.links
    assert ends.identity(0) == f"w (other, {name})"
    assert ends.column("capacity").decode([0]) == [{"other": 20, name: 10}]
    written = write_model(model)
    link = cast(dict[str, dict[str, dict[str, object]]], _records(written)["network"])["links"]["w"]
    assert link["capacity"] == {"other": 20, "spine[$capacity-k]": "$cap"}
    assert link["ends"] == ["spine[$k]", "$name"]
    assert write_model(build_model(_records(written))) == written


def test_distinct_named_pattern_positions_remain_distinct_declarations() -> None:
    def model(end: str) -> Model:
        return build_model(
            {
                "vars": {"k": 1},
                "network": {
                    "nodes": {"s": {"expand": {"vars": [{"x": [1, 2]}, {"y": [1, 2]}]}}, "t": {}},
                    "links": {"w": {"ends": [end, "t"], "capacity": 10}},
                },
            }
        )

    left, right = model("s[$k][1]"), model("s[1][$k]")
    assert left.links.identity(0) == right.links.identity(0) == "w (s[1][1], t)"
    assert left != right
    assert left.with_vars({"k": 2}).links.identity(0) == "w (s[2][1], t)"
    assert right.with_vars({"k": 2}).links.identity(0) == "w (s[1][2], t)"


def test_a_list_cannot_fill_part_of_an_address() -> None:
    doc = {
        "network": {
            "nodes": {"spine": {"count": 2}, "other": {}},
            "links": {"w": {"ends": ["spine[$k]", "other"], "capacity": 10}},
        }
    }
    assert len(build_model({**doc, "vars": {"k": 2}}).links) == 1
    with pytest.raises(Refused) as caught:
        build_model({**doc, "vars": {"k": [1, 2]}})
    (issue,) = caught.value.refusals
    assert issue.rule == "type"
    assert issue.places[0].key_path == ("network", "links", "w", "ends", Index(0))
    assert "ends: $k must supply a whole number or a name" in issue.message
    assert "$k ([1, 2] from vars)" in issue.message


@pytest.mark.parametrize("value", ["$b", {"paths": ["spine[$b]"]}])
def test_one_definition_cannot_read_another_even_when_unused(value: object) -> None:
    assert build_model({"vars": {"a": 2, "b": 1}}).nodes.address([]) == []
    with pytest.raises(Refused) as caught:
        build_model({"vars": {"a": value, "b": 1}})
    (issue,) = caught.value.refusals
    assert (issue.rule, issue.message) == ("invalid-var", "vars.a cannot read $b")
    assert issue.places[0].key_path == ("vars", "a")


def test_a_whole_value_without_a_binding_is_refused() -> None:
    assert ask(build_model(_records(_DEFINITIONS + _VARIANT)), "fit").states == _literal_states(16_777_214)
    with pytest.raises(Refused) as caught:
        build_model(_records(_DEFINITIONS + _MODEL.replace("AMOUNT", "$unknown")))
    (issue,) = caught.value.refusals
    assert issue.rule == "unbound-variable"
    assert issue.message == (
        "unbound variable $unknown. Define it in `vars` or bind it in an `expand.vars` column"
    )
    assert issue.places[0].key_path == ("domains", "left", "drain", "soft", "metric")


@pytest.mark.parametrize(
    ("field", "value", "column"),
    [
        ("rate", "Mb/s", 9),
        ("time", "ms", 9),
        ("length", "m", 11),
        ("precision", 0.5, 14),
        ("resolution", 2, 15),
    ],
)
def test_units_read_whole_named_values(tmp_path: Path, field: str, value: str | float, column: int) -> None:
    key_path = ("units", field)
    text = f"units:\n  {field}: $u\n"
    literal = build_model({"units": {field: value}})
    assert getattr(literal.units, field) == Stated(value, Place("<records#1>", key_path=key_path))

    yaml_place = Place(str(tmp_path / "model.yaml"), 2, column, key_path)
    records_place = Place("<records#1>", key_path=key_path)
    for build, place in (
        (lambda: _read(tmp_path, text), yaml_place),
        (lambda: build_model({"units": {field: "$u"}, "vars": {"other": value}}), records_place),
    ):
        with pytest.raises(Refused) as caught:
            build()
        assert caught.value.refusals == (
            Refusal("unbound-variable", "unbound variable $u. Define it in `vars`", (place,)),
        )

    library = tmp_path / "units-library.yaml"
    library.write_text(f"vars: {{u: {value}}}\n", encoding="utf-8")
    named = _read(tmp_path, text, library)
    assert getattr(named.units, field) == Stated(value, yaml_place)
    assert model_document(named)["units"] == {field: "$u"}
    mapped = build_model({"units": {field: "$u"}, "vars": {"u": value}})
    assert getattr(mapped.units, field) == Stated(value, records_place)


def test_an_embedded_unit_refusal_points_at_the_read() -> None:
    document = read_document("model:\n  units:\n    time: $clock\n", name="study.yaml")
    with pytest.raises(Refused) as caught:
        build_model(document.part("model"))
    assert caught.value.refusals == (
        Refusal(
            "unbound-variable",
            "unbound variable $clock. Define it in `vars`",
            (Place("study.yaml", 3, 11, ("units", "time")),),
        ),
    )


@pytest.mark.parametrize(
    ("text", "unit", "replacement", "range_message"),
    [
        (
            "  resolution: 3\n",
            "resolution",
            "auto",
            "write resolution: auto or a power of two from 2^-32 to 2^32",
        ),
        ("  precision: 0\n", "precision", "0.5", "write precision greater than zero and at most 0.5"),
    ],
)
def test_unit_refusals_keep_numeric_ranges_and_source_order(
    tmp_path: Path, text: str, unit: str, replacement: str, range_message: str
) -> None:
    source = str(tmp_path / "model.yaml")
    control = _read(tmp_path, f"units:\n  {unit}: {replacement}\n  length: km\n")
    assert control.units.length == Stated("km", Place(source, 3, 11, ("units", "length")))
    with pytest.raises(Refused) as caught:
        _read(tmp_path, "units:\n" + text + "  length: $distance\n")
    assert caught.value.refusals == (
        Refusal("range", range_message, (Place(source, 2, len(unit) + 5, ("units", unit)),)),
        Refusal(
            "unbound-variable",
            "unbound variable $distance. Define it in `vars`",
            (Place(source, 3, 11, ("units", "length")),),
        ),
    )


def test_units_still_report_grammar_errors_before_numeric_ranges(tmp_path: Path) -> None:
    with pytest.raises(Refused) as caught:
        _read(tmp_path, "units:\n  resolution: 3\n  length: cm\n")
    assert caught.value.refusals == (
        Refusal(
            "type",
            "units length: invalid value 'cm'. Write one of: m, km",
            (Place(str(tmp_path / "model.yaml"), 3, 11, ("units", "length")),),
        ),
    )


def test_a_wrong_metric_names_its_field_and_variable(tmp_path: Path) -> None:
    bad = "vars: {max-metric: large}\n" + _VARIANT
    for build in (lambda: _read(tmp_path, bad), lambda: build_model(_records(bad))):
        with pytest.raises(Refused) as caught:
            build()
        issues: tuple[Refusal, ...] = caught.value.refusals
        assert [issue.rule for issue in issues] == ["type", "type"]
        for domain, issue in zip(("left", "right"), issues, strict=True):
            assert issue.places[0].key_path == ("domains", domain, "drain", "soft", "metric")
            assert issue.message == (
                f"domains {domain!r} drain.soft.metric must be a finite number. "
                "Read $max-metric ('large' from vars)"
            )


def test_unused_values_are_kept_and_whole_values_keep_their_types(tmp_path: Path) -> None:
    definitions = {"node": {"attrs": {"aliases": ["A", "B"]}}, "flag": True, "spare": {"note": "unused"}}
    model = build_model(
        {"vars": definitions, "network": {"nodes": {"a": "$node", "b": {"local_repair": "$flag"}}}}
    )
    assert model.nodes.column("attrs.aliases").decode([0]) == [("A", "B")]
    assert model.nodes.column("local_repair").decode([1]) == [True]
    written = write_model(model)
    assert _records(written)["vars"] == definitions
    assert _records(written)["network"] == {"nodes": {"a": "$node", "b": {"local_repair": "$flag"}}}
    assert write_model(_read(tmp_path, written)) == written


@pytest.mark.parametrize(
    ("text", "token", "line", "column"),
    [
        ("vars: {unused: &unused [1, 2]}\n", "anchor &unused", 1, 16),
        ("network: {nodes: {n: *missing}}\n", "alias *missing", 1, 22),
        ("&root {network: {nodes: {n: {}}}}\n", "anchor &root", 1, 1),
        ("network: {nodes: {&name n: {}}}\n", "anchor &name", 1, 19),
    ],
)
def test_unsupported_yaml_forms_get_the_general_refusal(
    tmp_path: Path, text: str, token: str, line: int, column: int
) -> None:
    good = _read(tmp_path, "network: {nodes: {n: {attrs: {text: '&name *missing'}}}}\n")
    assert good.nodes.column("attrs.text").decode([0]) == ["&name *missing"]
    with pytest.raises(Refused) as caught:
        _read(tmp_path, text)
    (issue,) = caught.value.refusals
    assert (issue.rule, issue.message) == ("invalid-yaml", f"YAML {token} is not part of the language")
    assert (issue.places[0].line, issue.places[0].column) == (line, column)


@pytest.mark.parametrize("written_attrs_last", [False, True])
def test_writing_keeps_a_named_map_and_other_dotted_statements(
    tmp_path: Path, written_attrs_last: bool
) -> None:
    items = [("attrs", "$tags"), ("attrs.location", "yard")]
    if written_attrs_last:
        items.reverse()
    model = build_model({"vars": {"tags": {"role": "edge"}}, "network": {"nodes": {"n": dict(items)}}})
    written = write_model(model)
    assert "attrs: $tags\n" in written
    assert "attrs.location: yard\n" in written
    restored = _read(tmp_path, written)
    assert restored == model
    assert write_model(restored) == written
    assert restored.nodes.column("attrs.role").decode([0]) == ["edge"]
    assert restored.nodes.column("attrs.location").decode([0]) == ["yard"]
    changed = restored.with_vars({"tags": {"role": "spine"}})
    assert changed.nodes.column("attrs.role").decode([0]) == ["spine"]
    assert changed.nodes.column("attrs.location").decode([0]) == ["yard"]


@pytest.mark.parametrize(
    ("body", "binds"),
    [
        ("rules: [{nodes: 'dev[$k]', set: {location: 'site[$k]'}}]\n", "a rule selection"),
        (
            "network.links: {w: {ends: ['dev[$k]', 'other[$k]'], capacity: 1}}\n",
            "the end relation",
        ),
        (
            "network.links: {w: {ends: [{nodes: 'dev[$k]'}, 'other[$k]'], capacity: 1}}\n",
            "the end relation",
        ),
        (
            "network.links: {w: {ends: [['dev[$k]', 'x[$k]'], 'other[$k]'], capacity: 1}}\n",
            "the end relation",
        ),
        (
            "network.links: {w: {ends: ['dev[group $k of size 1]', other], capacity: 1}}\n",
            "a counting form",
        ),
    ],
)
def test_a_named_value_cannot_take_over_a_binding_pattern(tmp_path: Path, body: str, binds: str) -> None:
    text = (
        "physical: {site: {count: 2}}\nnetwork:\n"
        "  nodes: {dev: {count: 2}, other: {count: 2}, x: {count: 2}}\n"
    )
    text += body.replace("network.links:", "  links:")
    library = tmp_path / "lib.yaml"
    library.write_text("vars: {k: 1}\n")
    with pytest.raises(Refused) as caught:
        _read(tmp_path, text, library)
    (issue,) = caught.value.refusals
    assert (issue.rule, issue.message) == ("binding-conflict", f"$k is bound by both {binds} and vars")
    assert [Path(place.source).name for place in issue.places] == ["model.yaml", "lib.yaml"]
    assert issue.places[1].key_path == ("vars", "k")


@pytest.mark.parametrize("elsewhere_in_library", [False, True])
def test_library_reads_only_its_own_named_values(tmp_path: Path, elsewhere_in_library: bool) -> None:
    blueprint = """\
blueprints:
  Pod:
    nodes: {s: {}, t: {}}
    links: {u: {ends: [s, t], capacity: $cap}}
"""
    library = tmp_path / "pods.yaml"
    library.write_text("vars: {cap: 7}\n" + blueprint)
    model = "network: {nodes: {pod: {blueprint: Pod}}}\n"
    assert _read(tmp_path, model, library).links.column("capacity").decode([0]) == [7]
    library.write_text(blueprint)
    other = tmp_path / "other.yaml"
    other.write_text("vars: {cap: 7}\n")
    with pytest.raises(Refused) as caught:
        if elsewhere_in_library:
            _read(tmp_path, model, library, other)
        else:
            _read(tmp_path, "vars: {cap: 7}\n" + model, library)
    (issue,) = caught.value.refusals
    assert issue.rule == "unbound-variable" and "$cap" in issue.message
    assert Path(issue.places[0].source).name == "pods.yaml"


def test_library_scope_is_checked_before_field_validation_and_keeps_local_columns() -> None:
    document = {"vars": {"k": 3}, "network": {"nodes": {"pod": {"blueprint": "Pod"}}}}
    library = {"blueprints": {"Pod": {"nodes": {"leaf": {"count": "$k"}}}}}
    with pytest.raises(Refused) as caught:
        build_model(document, [library])
    (issue,) = caught.value.refusals
    assert (issue.rule, issue.message) == (
        "unbound-variable",
        "unbound variable $k. Define it in this library's `vars`",
    )
    local = {"expand": {"vars": [{"k": ["access", "core"]}]}, "attrs.role": "$k"}
    scoped = {"blueprints": {"Pod": {"nodes": {"leaf": local}}}}
    model = build_model(document, [scoped])
    assert model.nodes.column("attrs.role").decode([1, 2]) == ["access", "core"]


@pytest.mark.parametrize("bad", [None, float("nan"), "large", "$another"])
def test_variant_arguments_are_not_errors_in_the_source_file(tmp_path: Path, bad: object) -> None:
    text = (
        "# authored comment\n\n"
        "vars: {cap: 10, tag: edge}\n\n"
        "network:\n"
        "  nodes: {a: {attrs.role: $tag}, b: {}}\n"
        "  links: {l: {ends: [a, b], capacity: $cap}}\n"
    )
    original = _read(tmp_path, text)
    path = tmp_path / "saved.nlm"
    save_model(original.with_vars({"tag": "core"}), path)
    variant = load_model(path)
    for model in (original, original.with_vars({"tag": "core"}), variant):
        column = model.links.column("capacity")
        assert (model.place(int(column.place[0])).line, model.place(int(column.place[0])).column) == (7, 39)
        with pytest.raises(Refused) as caught:
            model.with_vars({"cap": bad})
        (issue,) = caught.value.refusals
        assert issue.message.startswith("with_vars value for $cap:")
        assert issue.with_vars == ("cap",)
        assert issue.places == ()
    assert variant.with_vars({"cap": 24}).links.column("capacity").decode([0]) == [24]
    assert (tmp_path / "model.yaml").read_text() == text


def test_a_refusal_below_a_named_record_mentions_the_read() -> None:
    text = """\
vars: {rec: {capacity: 10, ends: [a, b], colour: red}}
network: {nodes: {a: {}, b: {}}, links: {l: $rec}}
"""
    with pytest.raises(Refused) as caught:
        build_model(_records(text))
    (issue,) = caught.value.refusals
    assert issue.rule == "unknown-key" and "colour" in issue.message and "$rec" in issue.message
    valid = build_model(_records(text.replace(", colour: red", "")))
    with pytest.raises(Refused) as changed:
        valid.with_vars({"rec": {"capacity": 10, "ends": ["a", "b"], "colour": "red"}})
    (argument,) = changed.value.refusals
    assert argument.message.startswith("with_vars value for $rec:") and argument.places == ()


def test_equality_keeps_the_location_of_a_named_read() -> None:
    text = """\
vars: {c: 5}
network:
  nodes: {a: {}, b: {}}
  links:
    l1: {ends: [a, b], capacity: FIRST}
    l2: {ends: [a, b], capacity: SECOND}
"""
    a = build_model(_records(text.replace("FIRST", "$c").replace("SECOND", "5")))
    b = build_model(_records(text.replace("FIRST", "5").replace("SECOND", "$c")))
    assert a != b


def test_equality_keeps_a_named_read_in_a_map_key() -> None:
    text = """\
vars: {k: 2}
network:
  nodes: {a: {count: 2}, b: {}}
  links:
    l: {ends: ['a[2]', b], capacity: {'KEY': 1, b: 2}}
"""
    assert build_model(_records(text.replace("KEY", "a[$k]"))) != build_model(
        _records(text.replace("KEY", "a[2]"))
    )


def test_nominal_values_cannot_read_a_variable_in_a_map_key() -> None:
    with pytest.raises(Refused) as caught:
        build_model(_records("vars: {a: x, b: {$a: 1}}\nnetwork: {nodes: {n: {attrs: $b}}}\n"))
    (issue,) = caught.value.refusals
    assert (issue.rule, issue.message) == ("invalid-var", "vars.b cannot read $a")


def test_a_dotted_field_refusal_mentions_the_named_read() -> None:
    text = """\
vars: {m: large, routing: shortest_paths}
network: {nodes: {a: {}}}
domains:
  net: {nodes: '**', forwarding.routing: $routing, drain.soft.metric: $m}
"""
    with pytest.raises(Refused) as caught:
        build_model(_records(text))
    (issue,) = caught.value.refusals
    assert issue.rule == "type" and "drain.soft.metric" in issue.message
    assert issue.message.endswith("Read $m ('large' from vars)")


def test_a_refusal_above_two_reads_names_both() -> None:
    text = """\
vars: {x: a, y: a}
network: {nodes: {a: {}, b: {}}, links: {ab: {ends: [$x, $y], capacity: 10}}}
"""
    with pytest.raises(Refused) as caught:
        build_model(_records(text))
    (issue,) = caught.value.refusals
    assert issue.rule == "link-has-no-pair"
    assert "$x ('a' from vars), $y ('a' from vars)" in issue.message


def test_a_refusal_beside_a_read_names_it() -> None:
    text = """\
vars: {role: missing}
network: {nodes: {a: {attrs.role: core}}}
maintenance:
  m: {select: {nodes: '**', match: {attrs.role: $role}}, phases: [{drain: hard}]}
"""
    with pytest.raises(Refused) as caught:
        build_model(_records(text))
    (issue,) = caught.value.refusals
    assert issue.rule == "selection-finds-nothing" and "$role ('missing' from vars)" in issue.message
    assert issue.places[0].key_path == ("maintenance", "m", "select", "nodes")
    stable = build_model(_records(text.replace("role: missing", "role: core")))
    with pytest.raises(Refused) as changed:
        stable.with_vars({"role": "missing"})
    (argument,) = changed.value.refusals
    assert argument.message.startswith("with_vars value for $role:") and not argument.places


def test_an_ask_refusal_names_a_read_even_after_loading_a_saved_model(tmp_path: Path) -> None:
    text = """\
vars: {k: 10, effect: down}
network:
  nodes: {a: {}, b: {}}
  links:
    l: {count: 30, ends: [a, b], capacity: 1}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
failures:
  f: {links: l, any: $k, effect: $effect}
demands:
  d: {source: a, destination: b, rate: 1}
questions:
  q: {type: placement, demands: d, failures: [f]}
"""
    variant = _read(tmp_path, text).with_vars({"effect": "drop"})
    path = tmp_path / "saved.nlm"
    save_model(variant, path)
    with pytest.raises(Refused) as caught:
        ask(load_model(path), "q")
    (issue,) = caught.value.refusals
    assert issue.rule == "not-implemented" and "$k (10 from vars)" in issue.message
    assert issue.places[0].key_path == ("failures", "f", "any")
    assert not issue.message.startswith("with_vars")
    with pytest.raises(Refused) as new:
        ask(variant.with_vars({"k": 11}), "q")
    (changed,) = new.value.refusals
    assert changed.message.startswith("with_vars value for $k:") and changed.places == ()


@pytest.mark.parametrize("vars_section", ["vars: {unused: 1}", "vars: {r: leaf}"])
def test_scalar_and_unused_vars_keep_the_normal_writer(vars_section: str) -> None:
    role = "$r" if "r: leaf" in vars_section else "leaf"
    written = write_model(
        build_model(_records(f"{vars_section}\nnetwork: {{nodes: {{n: {{attrs.role: {role}}}}}}}"))
    )
    assert _records(written)["network"] == {"nodes": {"n": {"attrs": {"role": role}}}}


@pytest.mark.parametrize("library", [False, True])
def test_writer_keeps_dotted_named_reads_in_blueprints(tmp_path: Path, library: bool) -> None:
    definitions = """\
vars: {role: spine}
blueprints:
  Pod:
    nodes: {s: {attrs.role: $role}}
"""
    instance = "network: {nodes: {pod: {blueprint: Pod}}}\n"
    if library:
        source = tmp_path / "pods.yaml"
        source.write_text(definitions)
        original = _read(tmp_path, instance, source)
        source.write_text(definitions.replace("attrs.role: $role", "attrs.role: spine"))
        literal = _read(tmp_path, instance, source)
    else:
        original = _read(tmp_path, definitions + instance)
        literal = _read(tmp_path, definitions.replace("attrs.role: $role", "attrs.role: spine") + instance)
    assert original != literal
    written = write_model(original)
    assert "role: $role" in written
    restored = _read(tmp_path, written)
    assert restored == original
    assert write_model(restored) == written
    changed = original.with_vars({"role": "core"})
    assert restored.with_vars({"role": "core"}) == changed
    assert changed.nodes.column("attrs.role").decode([1]) == ["core"]


@pytest.mark.parametrize("field", ["capacity", "metric", "via"])
def test_a_link_can_read_one_name_in_an_end_and_another_field(field: str) -> None:
    model = build_model(
        {
            "vars": {"i": 2},
            "physical": {"p": {"count": 3, "ends": ["P", "Q"]}, "P": {}, "Q": {}},
            "network": {
                "nodes": {"a": {"count": 3, "location": "P"}, "c": {"location": "Q"}},
                "links": {
                    "l": {
                        "ends": ["a[$i]", "c"],
                        "capacity": 10,
                        field: "p[$i]" if field == "via" else {"a[$i]": 7, "c": 5},
                    }
                },
            },
        }
    )
    assert model.links.identity(0) == "l (a[2], c)"
    if field == "via":
        assert model.physical.address(model.links.relation(field).targets_at(0)) == ["p[2]"]
    else:
        assert model.links.column(field).decode([0]) == [{"a[2]": 7, "c": 5}]


def test_two_named_nodes_in_one_selection_do_not_relate() -> None:
    model = build_model(
        {
            "vars": {"i": 2},
            "network": {"nodes": {"a": {"count": 3}, "b": {"count": 3}}},
            "domains": {"d": {"nodes": ["a[$i]", "b[$i]"]}},
        }
    )
    assert model.nodes.address(model.domains.relation("contains_nodes").targets_at(0)) == ["a[2]", "b[2]"]


def test_a_failure_can_read_one_name_in_links_and_from() -> None:
    model = build_model(
        {
            "vars": {"k": 1},
            "network": {
                "nodes": {"a": {"count": 2}, "b": {"count": 2}},
                "links": {"l": {"count": 2, "ends": ["a[1]", "b[1]"], "capacity": 10}},
            },
            "failures": {"f": {"links": "l[$k]", "from": "a[$k]"}},
        }
    )
    assert model.links.address(model.failures.relation("links").targets_at(0)) == ["l[1]"]
    assert model.failures.column("from").decode([0]) == ["a[1]"]


@pytest.mark.parametrize("counted", [False, True])
def test_demands_read_named_values_independently_at_both_ends(counted: bool) -> None:
    text = """
network: {nodes: {a: {count: 2}, b: {count: 2}}}
demands:
  d: {source: 'a[$i]', destination: 'b[$i]', rate: 1 COUNT}
""".replace("COUNT", ", count: 3" if counted else "")
    if counted:
        with pytest.raises(Refused) as unbound:
            build_model(_records(text))
        assert {issue.rule for issue in unbound.value.refusals} == {"unbound-variable"}
        assert {issue.places[0].key_path for issue in unbound.value.refusals} == {
            ("demands", "d", "source"),
            ("demands", "d", "destination"),
        }

    model = build_model(_records("vars: {i: 2}\n" + text))
    addresses = ["d[1]", "d[2]", "d[3]"] if counted else ["d"]
    assert model.demands.address(range(len(addresses))) == addresses
    for end, expected in (("source", "a[2]"), ("destination", "b[2]")):
        relation = model.demands.relation(end)
        assert [model.nodes.address(relation.targets_at(row)) for row in range(len(addresses))] == [
            [expected] for _ in addresses
        ]


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        (
            "vars: {c: 5}\nnetwork: {nodes: {a: {}, b: {}},"
            " links: {l: {ends: [a, b], capacity: $c, metric: -1}}}\n",
            "range",
        ),
        ("vars: {r: x}\nnetwork: {nodes: {a: {attrs: {role: $r}, colour: red}}}\n", "unknown-key"),
    ],
)
def test_a_literal_error_does_not_name_an_unrelated_read(text: str, rule: str) -> None:
    with pytest.raises(Refused) as caught:
        build_model(_records(text))
    (issue,) = caught.value.refusals
    assert issue.rule == rule and "from vars" not in issue.message


def test_a_carrier_refusal_names_the_end_read_and_attributes_a_replacement() -> None:
    text = """\
vars: {site: A}
physical:
  PA: {}
  PB: {}
  span: {ends: [PA, PB], length: 800}
network:
  nodes: {A: {location: PA}, B: {location: PB}, T: {location: PB}}
  links:
    at: {ends: [$site, T], capacity: 10, via: span}
"""
    with pytest.raises(Refused) as file_error:
        build_model(_records(text.replace("site: A", "site: B")))
    (issue,) = file_error.value.refusals
    assert issue.rule == "end-outside-carrier" and "$site ('B' from vars)" in issue.message
    original = build_model(_records(text))
    with pytest.raises(Refused) as arg_error:
        original.with_vars({"site": "B"})
    (argument,) = arg_error.value.refusals
    assert argument.message.startswith("with_vars value for $site:") and argument.places == ()


def test_an_exact_study_refusal_names_a_replaced_count_in_its_pool() -> None:
    text = """\
vars: {k: 4, n: 5}
network:
  nodes: {a: {}, b: {}}
  links:
    l: {count: $n, ends: [a, b], capacity: 1}
domains:
  net: {nodes: '**', forwarding.routing: shortest_paths}
failures:
  f: {links: l, any: $k}
demands:
  d: {source: a, destination: b, rate: 1}
questions:
  q: {type: placement, demands: d, failures: [f]}
"""
    original = build_model(_records(text))
    assert len(ask(original, "q").studies[0].cases.causes) == 6
    with pytest.raises(Refused) as caught:
        ask(original.with_vars({"n": 100}), "q")
    (issue,) = caught.value.refusals
    assert issue.places == ()
    assert issue.message.startswith("with_vars value for $n: study 'f' has 3921225 exact outcomes")


def test_a_bad_nested_variant_argument_has_no_file_place() -> None:
    model = build_model(_records("vars: {tags: {role: x}}\nnetwork: {nodes: {a: {attrs: $tags}}}\n"))
    with pytest.raises(Refused) as caught:
        model.with_vars({"tags": {"role": None}})
    (issue,) = caught.value.refusals
    assert (issue.rule, issue.places) == ("null", ())
    assert issue.message.startswith("with_vars value for $tags:")


def test_a_replacement_can_cause_a_binding_conflict() -> None:
    model = build_model(
        _records("vars: {k: 2, axes: [{j: [1, 2]}]}\nnetwork: {nodes: {n: {expand: {vars: $axes}}}}\n")
    )
    with pytest.raises(Refused) as caught:
        model.with_vars({"axes": [{"k": [1, 2]}]})
    (issue,) = caught.value.refusals
    assert issue.rule == "binding-conflict" and issue.places == ()
    assert issue.message.startswith("with_vars value for $axes:")


def test_bind_sections_uses_model_grammar_before_resolving_references() -> None:
    from netlab_model import bind_sections, valid_name

    link = {"ends": ["A[$i]", "B"], "capacity": "$cap"}
    bound = bind_sections({"vars": {"i": 1, "cap": 7, "unused": True}, "network": {"links": {"l": link}}})
    assert bound == {
        "vars": {"i": 1},
        "network": {"links": {"l": {"ends": ["A[$i]", "B"], "capacity": 7}}},
    }
    assert link["capacity"] == "$cap"
    assert valid_name("cut-set") and not valid_name("a.b") and not valid_name("network")
    local = {"physical": {"p": {"expand": {"vars": [{"k": [1, 2]}]}, "length": "$k"}}}
    assert bind_sections(local) == local
    with pytest.raises(Refused) as caught:
        bind_sections({**local, "vars": {"k": 3}})
    assert caught.value.refusals[0].rule == "binding-conflict"
    assert bind_sections({"vars": {"a": [1, 2]}, "physical": {"p": {"attrs.ids": "$a"}}}) == {
        "physical": {"p": {"attrs.ids": [1, 2]}}
    }


def test_selected_studies_are_resolved_without_generating_cases() -> None:
    assert build_model({}).question_studies is None
    model = build_model(
        {
            "network": {"nodes": {"A": {}, "B": {}}},
            "demands": {"d": {"source": "A", "destination": "B", "rate": 1}},
            "failures": {"x": {"nodes": "A"}, "y": {"nodes": "B"}},
            "questions": {
                "q": {"type": "placement", "demands": "d", "failures": ["y", "x"]},
                "r": {"type": "placement", "demands": "d"},
            },
        }
    )
    studies = model.question_studies
    assert studies is not None
    assert [model.failures.addresses[int(i)] for i in studies.targets_at(0)] == ["y", "x"]
    assert not len(studies.targets_at(1))
