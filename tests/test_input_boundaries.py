"""Input boundaries and controls that distinguish the reported outcome."""

import subprocess
import sys
from pathlib import Path

import pytest

from netlab_model import Refused, build_model, read_model, write_model


def test_zero_traffic_families_hold_no_members() -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"count": 0, "source": "a", "destination": "b", "rate": 1}},
            "questions": {"q": {"count": 0, "type": "placement"}},
        }
    )
    assert len(model.demands) == len(model.questions) == 0
    assert [family.pattern for family in model.demands.families] == ["d"]
    assert [family.pattern for family in model.questions.families] == ["q"]


def test_yaml_event_reader_runs_with_assertions_disabled(tmp_path: Path) -> None:
    source = tmp_path / "link.yaml"
    source.write_text("network: {nodes: {a: {}, b: {}}, links: {w: {ends: [a, b], capacity: 10}}}\n")
    code = (
        "from pathlib import Path; from netlab_model import read_model; import sys; "
        "print(read_model(Path(sys.argv[1])).links.identity(0))"
    )
    assert subprocess.check_output([sys.executable, "-O", "-c", code, str(source)], text=True) == "w (a, b)\n"


def test_very_wide_decimal_round_trips_and_ambiguous_text_is_quoted(tmp_path: Path) -> None:
    value = 10**4500 + 1
    model = build_model({"components": {"c": {"capex": value, "attrs.code": "08"}}})
    path = tmp_path / "written.yaml"
    output = write_model(model)
    assert "'08'" in output
    path.write_text(output)
    assert read_model(path) == model
    assert read_model(path).components.column("capex").decode([0]) == [value]
    path.write_text(output.replace("'08'", "08"))
    with pytest.raises(Refused) as error:
        read_model(path)
    assert error.value.refusals[0].rule == "type"


@pytest.mark.parametrize(
    ("data", "fragment"),
    [
        ({"network": {"nodes": {"a": {"count": 1.5}}}}, "count"),
        (
            {"network": {"nodes": {"a": {"count": 2}, "b": {}}, "links": {"w": {"ends": ["a[2..1]", "b"]}}}},
            "range",
        ),
        (
            {
                "network": {"nodes": {"a": {}, "b": {}}},
                "demands": {
                    "d": {"source": "a", "destination": "b", "rate": 1, "priority": 0.5},
                },
            },
            "priority",
        ),
    ],
)
def test_undecided_number_forms_name_missing_rule(data: dict[str, object], fragment: str) -> None:
    with pytest.raises(Refused) as error:
        build_model(data)
    (failure,) = error.value.refusals
    assert failure.rule == "missing-rule"
    assert failure.missing_rule is not None and fragment in failure.missing_rule


def test_whole_priority_reads_and_unknown_expand_key_is_refused() -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}},
            "demands": {
                "d": {"source": "a", "destination": "b", "rate": 1, "priority": 1.0},
            },
        }
    )
    assert model.demands.column("priority").decode([0]) == [1]
    with pytest.raises(Refused) as error:
        build_model({"physical": {"p": {"expand": {"vars": [{"s": ["a", "b"]}], "mod": "zip"}}}})
    assert error.value.refusals[0].rule == "invalid-expand"
    assert error.value.refusals[0].places[0].key_path[-1] == "mod"


def test_missing_range_index_is_named() -> None:
    with pytest.raises(Refused) as error:
        build_model({"physical": {"p": {"count": 3}, "r": {"segments": ["p[2..4]"]}}})
    assert error.value.refusals[0].elements == ("4",)


def test_holder_and_member_precedence_and_end_b_plant() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {
                    "a": {"location": "west", "nodes": {"p": {"location": "west/room"}}},
                    "b": {},
                },
                "links": {"w": {"ends": ["a/p", "b"], "capacity": 10}},
            },
            "physical": {"west": {"physical": {"room": {}}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {
                "gold": {
                    "priority": 1,
                    "demands": {
                        "d": {"source": "a/p", "destination": "b", "rate": 1, "priority": 2},
                    },
                }
            },
            "questions": {"group": {"questions": {"leaf": {"type": "placement", "max_loss": 0}}}},
        }
    )
    assert model.nodes.effective("location").value.decode([1]) == ["west/room"]
    assert model.demands.effective("priority").value.decode([1]) == [2]
    assert model.questions.column("is_group").decode([0, 1]) == [True, False]
    assert model.links.column("end_b").decode([0]) == ["b"]
    with pytest.raises(Refused, match="node 'b': undeclared field 'extra_field'") as error:
        build_model({"network": {"nodes": {"b": {"extra_field": True}}}})
    assert error.value.refusals[0].places[0].key_path == ("network", "nodes", "b", "extra_field")


def test_yaml_merge_key_is_refused_by_the_statement(tmp_path: Path) -> None:
    control = tmp_path / "nodes.yaml"
    control.write_text("vars: {body: {}}\nnetwork: {nodes: {a: $body}}\n")
    assert read_model(control).nodes.address([0]) == ["a"]
    control.write_text("vars: {body: {}}\nnetwork: {nodes: {a: {<<: $body}}}\n")
    with pytest.raises(Refused) as error:
        read_model(control)
    (refusal,) = error.value.refusals
    assert refusal.rule == "merge-key"
    assert refusal.missing_rule is None
    assert refusal.places[0].line == 2
