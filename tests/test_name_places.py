"""Where a refusal of a name in a question's list or map of names points."""

from pathlib import Path
from typing import Any

import pytest
import yaml

import netlab_model as n

_HEAD = """vars: {plan: %s}
network: {nodes: {a: {}, b: {}}, links: {ab: {ends: [a, b], capacity: 10}}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}, drain: {soft: last_resort}}}
demands: {d: {source: a, destination: b, rate: 1}}
maintenance:
  first: {select: {links: ab}, phases: [{drain: soft}]}
  fix: {select: {links: ab}, phases: [{drain: soft}]}
"""
_RULE = (
    _HEAD + "questions: {q: {type: placement, demands: d}}\nrules: [{questions: q, set: {maintenance: %s}}]\n"
)
_OWN = _HEAD + "questions: {q: {type: placement, demands: d, maintenance: %s}}\n"


def _build(text: str) -> n.Model:
    return n.build_model(n.read_document(text, name="m.yaml"))


def _refusal(model: n.Model) -> n.Refusal:
    with pytest.raises(n.Refused) as error:
        n.ask(model, "q")
    (issue,) = error.value.refusals
    return issue


def _lines(issue: n.Refusal) -> list[tuple[int, int]]:
    return [(place.line, place.column) for place in issue.places]


@pytest.mark.parametrize(("text", "line"), [(_RULE, 10), (_OWN, 9)])
def test_a_wrong_name_in_a_list_is_marked_at_its_item(text: str, line: int) -> None:
    named = _refusal(_build(text % ("fix", "[fix,\n  missing]")))
    assert (named.elements, _lines(named)) == (("missing",), [(line, 3)])
    # The variable that supplies the name is named, and its use is marked.
    read = _refusal(_build(text % ("missing", "[fix,\n  $plan]")))
    assert _lines(read) == [(line, 3)] and "Read $plan" in read.message


@pytest.mark.parametrize("text", [_RULE, _OWN])
def test_a_wrong_name_from_with_vars_is_said_to_come_from_there(text: str, tmp_path: Path) -> None:
    model = _build(text % ("fix", "[first, $plan]")).with_vars({"plan": "missing"})
    issue = _refusal(model)
    assert (issue.with_vars, issue.places) == (("plan",), ())
    assert issue.message.startswith("with_vars value for $plan: ")
    n.save_model(model, tmp_path / "saved.model")
    assert _refusal(n.load_model(tmp_path / "saved.model")) == issue


def test_a_wrong_key_is_marked_whatever_supplies_its_value() -> None:
    model = _build(_OWN % ("{any: 1}", "{\n  missing: $plan}"))
    for asked in (model, model.with_vars({"plan": {"any": 1}})):
        issue = _refusal(asked)
        assert (_lines(issue), issue.with_vars) == ([(9, 12)], ())
        assert "$plan" not in issue.message
    # The way to the key is given too, which is all there is without a file.
    path = ("questions", "q", "maintenance", "missing")
    assert issue.places[0].key_path == path
    plain = n.build_model(yaml.safe_load(_OWN % ("{any: 1}", "{first: {any: 1}, missing: $plan}")))
    for asked in (plain, plain.with_vars({"plan": {"any": 1}})):
        issue = _refusal(asked)
        assert (issue.places[0].key_path, issue.with_vars) == (path, ())
        assert "$plan" not in issue.message
    # A variable that brings the key is named, and a replaced map brings its own keys.
    assert "Read $plan" in _refusal(_build(_OWN % ("{missing: {any: 1}}", "$plan"))).message
    whole = _build(_OWN % ("{fix: {any: 1}}", "$plan")).with_vars({"plan": {"missing": {"any": 1}}})
    assert _refusal(whole).with_vars == ("plan",)


def test_a_plan_named_twice_is_marked_at_both_places() -> None:
    assert _lines(_refusal(_build(_OWN % ("fix", "[fix,\n  fix]")))) == [(8, 60), (9, 3)]
    replaced = _build(_OWN % ("first", "[$plan,\n  fix]")).with_vars({"plan": "fix"})
    issue = _refusal(replaced)
    assert issue.with_vars == ("plan",) and "'fix' is named twice" in issue.message


@pytest.mark.parametrize("ruled", [True, False])
def test_a_wrong_campaign_is_marked_at_its_item(ruled: bool) -> None:
    question: dict[str, Any] = {"type": "loss_over_time", "demands": "d", "horizon": 1}
    listed = "campaigns: [\n  nope]"
    text = _HEAD % "fix" + (
        f"questions: {{q: {question}}}\nrules: [{{questions: q, set: {{{listed}}}}}]\n"
        if ruled
        else f"questions: {{q: {str(question)[:-1]}, {listed}}}}}\n"
    )
    with pytest.raises(n.Refused) as error:
        _build(text)
    (issue,) = error.value.refusals
    assert (issue.elements, _lines(issue)) == (("nope",), [(10 if ruled else 9, 3)])
