"""The receiver grammar is shared by direct, blueprint and parameter values."""

import pytest

from netlab_model import Refused, ask, build_model
from netlab_model._field_rules import receiver as receiver_rule
from netlab_model._grammar import address_parts, normalize_document, substituted_field
from netlab_model._records import Place, Refusal, fields, plain_value, producer_entry
from netlab_model._schema import receiver_paths


@pytest.mark.parametrize("route", ("written", "blueprint", "parameter"))
@pytest.mark.parametrize(
    ("kind", "field", "value", "rule"),
    [
        ("physical", "expand", {"vars": {"i": {"physical": "**", "group_by": 3}}}, "type"),
        ("physical", "expand", {"vars": {"i": ["a", "b"]}, "mod": "zip"}, "invalid-expand"),
        ("physical", "length", -1, "range"),
        ("failures", "path", "^a", "unknown-key"),
    ],
)
def test_receiving_field_values_share_the_same_validation(
    route: str, kind: str, field: str, value: object, rule: str
) -> None:
    if route == "written":
        document = {kind: {"x": {field: value}}}
    elif route == "blueprint":
        document = {"blueprints": {"B": {field: value}}, kind: {"x": {"blueprint": "B"}}}
    else:
        document = {
            "blueprints": {"B": {"params": {field: value}}},
            kind: {"x": {"blueprint": "B"}},
        }
    with pytest.raises(Refused) as error:
        build_model(document)
    assert [problem.rule for problem in error.value.refusals] == [rule]


@pytest.mark.parametrize("field", ("address", "place", "holder", "is_group"))
def test_written_names_cannot_spoof_question_columns(field: str) -> None:
    document: dict[str, object] = {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"w": {"ends": ["a", "b"], "capacity": 1}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "questions": {"q": {"type": "placement", "demands": "d"}},
    }
    model = build_model(document)
    assert model.questions.column("address").decode([0]) == ["q"]
    assert model.questions.column("is_group").decode([0]) == [False]
    assert isinstance(model.questions[0]["place"], int)
    with pytest.raises(Refused) as error:
        build_model({**document, "questions": {"q": {"type": "placement", "demands": "d", field: "bogus"}}})
    (issue,) = error.value.refusals
    assert issue.rule == "unknown-key"
    assert issue.places == (Place("<records#1>", key_path=("questions", "q", field)),)
    assert ask(model, "q").model is model


@pytest.mark.parametrize(
    "receiver", tuple(path for path in receiver_paths() if receiver_rule(*path) is not None)
)
@pytest.mark.parametrize("form", ("a", "/a", "a[1]", "a[1..2]", "a[$k]", "$s", "a/*", "a/**"))
def test_written_and_substituted_receivers_use_the_same_address_grammar(
    receiver: tuple[str, str], form: str
) -> None:
    owner, field = receiver
    key = field
    value: object = form
    if field in {"segments", "excluded_nodes", "excluded_links", "campaigns"}:
        value = [form]
    elif field == "ends":
        value = [form, "z"]
    elif field == "routing.prefer":
        key, value = "routing", {"prefer": [form]}
    elif field == "routing.exports":
        key, value = "routing", {"exports": [{"to": form, "learned_from": "z"}]}

    if owner == "peers" and field == "domains":
        value = [value, "z"]
    record = {"w": {key: value}}
    document: dict[str, object] = (
        {"network": {owner: record}}
        if owner in {"nodes", "links"}
        else {"routing": {owner: record}}
        if owner == "peers"
        else {owner: record}
    )
    root = Place("<test>")
    problems: list[Refusal] = []
    declaration = producer_entry(document, root, problems)
    direct = normalize_document(declaration, problems)
    assert not problems
    section = fields(direct, "document")
    if owner in {"nodes", "links"}:
        section = fields(section["network"], "network")
    if owner == "peers":
        section = fields(section["routing"], "routing")
    record_entry = fields(section[owner], owner)["w"]
    direct_field = fields(record_entry, "w")[key]

    # The same receiving place is used for comparison. Public provider tests
    # above check that each real route also preserves its supplying place.
    direct_record = fields(declaration, "document")
    if owner in {"nodes", "links"}:
        direct_record = fields(direct_record["network"], "network")
    if owner == "peers":
        direct_record = fields(direct_record["routing"], "routing")
    written = fields(fields(direct_record[owner], owner)["w"], "w")[key]
    supplied = substituted_field(owner, key, written, "w")
    if form == "/a" and receiver in {("physical", "ends"), ("domains", "domains")}:
        # These look in the holder first, so only a record in the root section can do without the slash.
        # Where a supplied value will stand is not known yet.
        assert plain_value(direct_field) == (["a", "z"] if field == "ends" else "a")
        assert plain_value(supplied) == value
    else:
        assert plain_value(supplied) == plain_value(direct_field)
        assert supplied.address == direct_field.address
    assert supplied.agreement == direct_field.agreement

    if owner == "peers" and field == "domains":
        assert isinstance(written.value, tuple)
        assert isinstance(direct_field.value, tuple)
        assert isinstance(supplied.value, tuple)
        operand = supplied.value[0]
        assert operand.address == direct_field.value[0].address
        assert operand.address is not None and operand.address[1] == address_parts(written.value[0], field)[1]
