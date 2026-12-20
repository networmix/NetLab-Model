"""Check question demand leaves when building and loading models."""

from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
from _answer_inputs import one_leaf_per_demand

import netlab_model as n
from netlab_model._columns import Relation, State, immutable

_BASE = """vars: {width: 1, target: G}
units: {rate: Gb/s, resolution: 1}
network:
  nodes: {a: {}, b: {}}
  links: {ab: {ends: [a, b], capacity: 10}}
domains: {N: {nodes: '**', forwarding: {routing: shortest_paths, admission: none}}}
demands:
  G: {demands: {leaf: {count: $width, source: a, destination: b, rate: 5}}}
"""
_SPARE = "  spare: {source: a, destination: b, rate: 7}\n"
_BODY = "questions: {q: {type: placement, demands: $target, max_loss: 0}}\n"
_RULE = """questions: {q: {type: placement, max_loss: 0}}
rules: [{questions: q, set: {demands: $target}}]
"""
_BODY_PATH = ("questions", "q", "demands")
_RULE_PATH = ("rules", n.Index(0), "set", "demands")
_FORMS = pytest.mark.parametrize(
    ("form", "key"), [(_BODY, _BODY_PATH), (_RULE, _RULE_PATH)], ids=["body", "rule"]
)


def _selection(model: n.Model, name: str = "q") -> tuple[State, list[str]]:
    row = int(model.questions.rows(name)[0])
    relation = model.questions.relation("demands")
    return State(relation.state[row]), model.demands.address(relation.targets_at(row))


@_FORMS
@pytest.mark.parametrize("spare", [False, True])
def test_empty_question_selection_refuses_at_assignment(
    form: str, key: tuple[str | n.Index, ...], spare: bool
) -> None:
    text = _BASE.replace("width: 1", "width: 0") + (_SPARE if spare else "") + form
    document = n.read_document(text, name="empty.yaml")
    with pytest.raises(n.Refused) as refused:
        n.build_model(document)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.places, issue.elements) == (
        "selection-finds-nothing",
        (document.place(*key),),
        ("q",),
    )
    assert "Read $target" in issue.message


@pytest.mark.parametrize("form", [_BODY, _RULE], ids=["body", "rule"])
@pytest.mark.parametrize(("rate", "scale", "offered"), [(5, 1, 5), (0, 1, 0), (9, 0, 0)])
def test_real_leaf_is_selected_at_any_rate_or_scale(form: str, rate: int, scale: int, offered: int) -> None:
    text = _BASE.replace("rate: 5", f"rate: {rate}, scale: {scale}") + _SPARE + form
    model = n.build_model(n.read_document(text, name="present.yaml"))
    assert _selection(model) == (State.STATED, ["G/leaf[1]"])
    assert n.ask(model, "q").pairs.demand_units(1) == (offered,)


@_FORMS
def test_replacing_selector_preserves_substitution_information(
    form: str, key: tuple[str | n.Index, ...], tmp_path: Path
) -> None:
    document = n.read_document(_BASE + _SPARE + form, name="variant.yaml")
    path = tmp_path / "model.zip"
    n.save_model(n.build_model(document), path)
    model = n.load_model(path)
    with pytest.raises(n.Refused) as empty_group:
        model.with_vars({"width": 0})
    (issue,) = empty_group.value.refusals
    assert (issue.rule, issue.places, issue.elements) == (
        "selection-finds-nothing",
        (document.place(*key),),
        ("q",),
    )
    with pytest.raises(n.Refused) as empty_value:
        model.with_vars({"target": ()})
    (issue,) = empty_value.value.refusals
    assert (issue.rule, issue.places, issue.elements) == ("selection-finds-nothing", (), ("q",))
    assert issue.message.startswith("with_vars value for $target:")
    assert _selection(model) == (State.STATED, ["G/leaf[1]"])


def test_empty_rule_selection_is_checked_in_its_own_context() -> None:
    text = (
        _BASE.replace("width: 1", "width: 0")
        + _SPARE
        + """questions: {q: {count: 2, type: placement}}
rules:
  - questions: 'q[$id]'
    expand: {mode: zip, vars: [{id: [1, 2]}, {choice: [spare, G]}]}
    set: {demands: $choice}
"""
    )
    document = n.read_document(text, name="contexts.yaml")
    with pytest.raises(n.Refused) as refused:
        n.build_model(document)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.places, issue.elements) == (
        "selection-finds-nothing",
        (document.place(*_RULE_PATH),),
        ("q[2]",),
    )
    valid = n.build_model(n.read_document(text.replace("width: 0", "width: 1"), name="valid-contexts.yaml"))
    assert _selection(valid, "q[1]") == (State.STATED, ["spare"])
    assert _selection(valid, "q[2]") == (State.STATED, ["G/leaf[1]"])


def test_written_and_resolved_writer_agreement() -> None:
    mixed = _BODY + "rules: [{questions: q, set: {demands: 'G/leaf[1]'}}]\n"
    model = n.build_model(n.read_document(_BASE + _SPARE + mixed, name="mixed.yaml"))
    assert _selection(model) == (State.STATED, ["G/leaf[1]"])
    text = (
        _BASE + _SPARE + "questions: {q: {type: placement}}\nrules:\n  - {questions: q, set: {demands: G}}\n"
    )
    repeated = n.read_document(text + "  - {questions: q, set: {demands: G}}\n", name="repeated.yaml")
    assert _selection(n.build_model(repeated)) == (
        State.STATED,
        ["G/leaf[1]"],
    )
    path = ("rules", n.Index(1), "set", "demands")
    for selector in ("'G/leaf[1]'", "[G, 'G/leaf[1]']", "spare"):
        different = text + f"  - {{questions: q, set: {{demands: {selector}}}}}\n"
        document = n.read_document(different, name="conflict.yaml")
        with pytest.raises(n.Refused) as refused:
            n.build_model(document)
        (issue,) = refused.value.refusals
        assert (issue.rule, issue.places) == (
            "stated-twice",
            (document.place(*_RULE_PATH), document.place(*path)),
        )
    empty = n.read_document(
        text.replace("width: 1", "width: 0").replace("set: {demands: G}", "set: {demands: spare}")
        + "  - {questions: q, set: {demands: G}}\n",
        name="empty-second-writer.yaml",
    )
    with pytest.raises(n.Refused) as refused:
        n.build_model(empty)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.places) == ("selection-finds-nothing", (empty.place(*path),))


@pytest.mark.parametrize("packed", [False, True], ids=["flat", "packed"])
def test_loading_stated_empty_demand_selection_refuses_old_archive(tmp_path: Path, packed: bool) -> None:
    document = n.read_document(_BASE + _SPARE + _RULE, name="old.yaml")
    model = n.build_model(document)
    tables = model.tables()
    questions = tables["questions"]
    written = questions.relation("demands")
    zeros = immutable([0, 0], np.int64)
    empty = immutable([], np.int64)
    old = Relation(
        zeros,
        None if packed else empty,
        written.state,
        written.places,
        written.pool,
        written.target_kind,
        packed=(empty, zeros) if packed else None,
    )
    tables["questions"] = questions._with_fields(relations={"demands": old})  # pyright: ignore[reportPrivateUsage]
    archive = tmp_path / "old.zip"
    n.save_model(replace(model, _tables=tables), archive)
    with pytest.raises(n.Refused) as refused:
        n.load_model(archive)
    (issue,) = refused.value.refusals
    assert issue.rule == "stored-form"
    assert "question 'q' demands finds nothing" in issue.message
    assert str(document.place(*_RULE_PATH)) in issue.message
    (place,) = issue.places
    assert place.source == str(archive)
    assert place.key_path[0] == "objects.json" and isinstance(place.key_path[1], int)
    assert place.key_path[2:] == ("offsets",)


@pytest.mark.parametrize(
    ("form", "rate"), [(_BODY, 5), (_RULE, 5), (_RULE, 0)], ids=["direct", "valid", "zero"]
)
def test_saved_selections_keep_their_rows_and_answers(tmp_path: Path, form: str, rate: int) -> None:
    form = form.replace(
        "max_loss: 0}}",
        "max_loss: 0}, missing: {type: placement}, flow: {type: max_flow, source: a, destination: b}}",
    )
    document = n.read_document(_BASE.replace("rate: 5", f"rate: {rate}") + _SPARE + form, name="valid.yaml")
    archive = tmp_path / "valid.zip"
    n.save_model(n.build_model(document), archive)
    model = n.load_model(archive)
    assert _selection(model, "missing") == (State.ABSENT, [])
    assert _selection(model, "flow") == (State.ABSENT, [])
    assert n.ask(model, "flow").flows is not None
    with pytest.raises(n.Refused) as missing:
        n.ask(model, "missing")
    assert missing.value.refusals[0].rule == "presence"
    assert _selection(model) == (State.STATED, ["G/leaf[1]"])
    request = n.ask(model, "q")
    assert request.pairs.demand_units(1) == (rate,)
    (plan,) = request.studies
    carried = np.array([[rate]], dtype=np.int64)
    zero = np.zeros_like(carried)
    study = n.ResultStudy(
        plan.name,
        ("ok",),
        carried,
        carried,
        zero,
        zero,
        zero,
        from_a=None,
        from_b=None,
        declared=(),
        resolved=(),
        discarded=(),
        discard_reason=(),
        leaves=request.leaves,
        state=plan.state,
        leaf_amounts=one_leaf_per_demand(
            request, offered=carried, delivered=carried, lost_capacity=zero, lost_path=zero, excused=zero
        ),
    )
    response = n.attach(model, request, n.Result(request.token, Fraction(1), (study,)))
    assert response.verdict == "held"
    (delivery,) = response.studies[0].delivery(0)
    assert (delivery.demand, delivery.units["offered"], delivery.units["delivered"]) == (
        "G/leaf[1]",
        rate,
        rate,
    )
