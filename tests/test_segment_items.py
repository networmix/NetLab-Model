"""One physical carrier per address in a written or rule-assigned chain."""

from pathlib import Path

import pytest
import yaml

from netlab_model import Index, Place, Refused, build_model, load_model, read_document, read_model, save_model

CHAIN = """physical:
  a: {}
  b: {}
  c: {}
  room: {}
  blank: {count: 0}
  span: {count: 2}
  span[1]: {ends: [a, b], length: 4}
  span[2]: {ends: [b, c], length: 7}
"""


def course(base: str, items: str, *, rule: bool) -> tuple[str, tuple[str | Index, ...]]:
    if rule:
        return (
            base + "  duct: {}\nrules:\n  - physical: duct\n    set: {segments: [" + items + "]}\n",
            ("rules", Index(0), "set", "segments"),
        )
    return base + "  duct: {segments: [" + items + "]}\n", ("physical", "duct", "segments")


@pytest.mark.parametrize("rule", [False, True], ids=["body", "rule"])
@pytest.mark.parametrize("as_text", [False, True], ids=["producer", "yaml"])
@pytest.mark.parametrize(
    ("items", "index", "operand", "expected", "elements"),
    [
        ("span", 0, "span", "names-two", ("span[1]", "span[2]")),
        ("span, room, duct", 0, "span", "names-two", ("span[1]", "span[2]")),
        ("'span[1]', blank", 1, "blank", "selection-finds-nothing", ()),
        ("blank", 0, "blank", "selection-finds-nothing", ()),
        ("'span[1]', room", 1, "room", "wrong-kind", ("room",)),
        ("'span[3]'", 0, "'span[3]'", "name-does-not-resolve", ("3",)),
        ("['span[1]']", 0, "['span[1]']", "missing-rule", ()),
    ],
)
def test_segment_refusal_marks_the_written_item(
    rule: bool,
    as_text: bool,
    items: str,
    index: int,
    operand: str,
    expected: str,
    elements: tuple[str, ...],
) -> None:
    text, path = course(CHAIN, items, rule=rule)
    name = "chain.yaml"
    document = read_document(text, name=name) if as_text else yaml.safe_load(text)
    with pytest.raises(Refused) as refused:
        build_model(document)
    (issue,) = refused.value.refusals
    key_path = (*path, Index(index))
    lines = text.splitlines()
    place = (
        Place(name, len(lines), lines[-1].index(operand) + 1, key_path)
        if as_text
        else Place("<records#1>", key_path=key_path)
    )
    assert (issue.rule, issue.elements, issue.places) == (expected, elements, (place,))


def test_a_relative_segment_address_is_checked_per_holder() -> None:
    data = """physical:
  a: {}
  b: {}
  frame:
    count: 2
    ends: [a, b]
    physical:
      duct: {segments: [part]}
  frame[1]:
    physical:
      part: {ends: [/a, /b], length: 4}
  frame[2]:
    physical:
      part: {count: 2, ends: [/a, /b], length: 4}
"""
    with pytest.raises(Refused) as refused:
        build_model(read_document(data, name="held.yaml"))
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.elements, issue.places) == (
        "names-two",
        ("frame[2]/part[1]", "frame[2]/part[2]"),
        (Place("held.yaml", 8, 25, ("physical", "frame", "physical", "duct", "segments", Index(0))),),
    )

    model = build_model(read_document(data.replace("count: 2, ends", "count: 1, ends"), name="held.yaml"))
    table = model.physical
    rows = table.rows(["frame[1]/duct", "frame[2]/duct"])
    assert table.column("segments").decode(rows) == [("frame[1]/part",), ("frame[2]/part[1]",)]
    assert table.effective("length").value.decode(rows) == [4, 4]


def test_wrong_kind_uses_the_first_agreeing_rule_item() -> None:
    text = (
        CHAIN
        + """  duct: {}
rules:
  - physical: duct
    expand: {vars: [{part: [room]}]}
    set: {segments: ['span[1]', $part]}
  - {physical: duct, set: {segments: ['span[1]', room]}}
"""
    )
    with pytest.raises(Refused) as refused:
        build_model(read_document(text, name="rule.yaml"))
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.elements, issue.places) == (
        "wrong-kind",
        ("room",),
        (Place("rule.yaml", 14, 33, ("rules", Index(0), "set", "segments", Index(1))),),
    )


def test_a_chain_waits_for_a_segment_whose_ends_come_from_a_late_rule() -> None:
    model = build_model(
        yaml.safe_load(
            CHAIN
            + """  left: {}
  duct: {segments: [left, 'span[2]']}
rules:
  - {physical: duct, match: {length: 11}, set: {attrs.checked: true}}
  - {physical: left, match: {attrs.ready: true}, set: {segments: ['span[1]']}}
  - {physical: left, set: {attrs.ready: true}}
"""
        )
    )
    table = model.physical
    rows = table.rows("duct")
    assert table.column("segments").decode(rows) == [("left", "span[2]")]
    assert table.effective("ends").value.decode(rows) == [("a", "c")]
    assert table.effective("length").value.decode(rows) == [11]
    assert table.column("attrs.checked").decode(rows) == [True]


@pytest.mark.parametrize("rule", [False, True], ids=["body", "rule"])
@pytest.mark.parametrize("as_text", [False, True], ids=["producer", "yaml"])
def test_a_loaded_chain_rechecks_each_item_when_its_family_width_changes(
    tmp_path: Path, rule: bool, as_text: bool
) -> None:
    base = """vars: {width: 1, caption: initial}
physical:
  a: {}
  b: {}
  c: {}
  lead: {ends: [a, b], length: 4}
  tail: {count: $width, ends: [b, c], length: 7}
"""
    source = tmp_path / "chain.yaml"
    archive = tmp_path / "chain.model"
    text, path = course(base, "lead, tail", rule=rule)
    text = text.replace("segments: [lead, tail]", "segments: [lead, tail], attrs.note: $caption")
    source.write_text(text)
    model = read_model(source) if as_text else build_model(yaml.safe_load(text))
    save_model(model, archive)
    source.unlink()
    loaded = load_model(archive)
    table = loaded.physical
    rows = table.rows("duct")
    assert table.column("segments").decode(rows) == [("lead", "tail[1]")]
    assert table.effective("ends").value.decode(rows) == [("a", "c")]
    assert table.effective("length").value.decode(rows) == [11]
    assert loaded.places == model.places

    lines = text.splitlines()
    key_path = (*path, Index(1))
    place = (
        Place(str(source), len(lines), lines[-1].index("tail") + 1, key_path)
        if as_text
        else Place("<records#1>", key_path=key_path)
    )
    revised = loaded.with_vars({"caption": "revised"}).physical
    assert revised.column("attrs.note").decode(rows) == ["revised"]
    assert revised.column("segments").decode(rows) == [("lead", "tail[1]")]
    assert revised.effective("length").value.decode(rows) == [11]
    for changes, expected, elements, message in (
        ({"width": 0}, "selection-finds-nothing", (), "a segment must name one carrier"),
        (
            {"width": 0, "caption": "revised"},
            "selection-finds-nothing",
            (),
            "a segment must name one carrier",
        ),
        (
            {"width": 2, "caption": "revised"},
            "names-two",
            ("tail[1]", "tail[2]"),
            "a segment names more than one carrier",
        ),
    ):
        with pytest.raises(Refused) as refused:
            loaded.with_vars(changes)
        (issue,) = refused.value.refusals
        assert (issue.rule, issue.elements, issue.places, issue.message) == (
            expected,
            elements,
            (place,),
            message,
        )
    assert loaded.with_vars({"width": 1}) == loaded


@pytest.mark.parametrize("rule", [False, True], ids=["body", "rule"])
def test_an_override_of_the_empty_segment_operand_is_reported(tmp_path: Path, rule: bool) -> None:
    text, _ = course("vars: {choice: 'span[2]', caption: initial}\n" + CHAIN, "'span[1]', $choice", rule=rule)
    text = text.replace(
        "segments: ['span[1]', $choice]", "segments: ['span[1]', $choice], attrs.note: $caption"
    )
    source = tmp_path / "chain.yaml"
    archive = tmp_path / "chain.model"
    source.write_text(text)
    save_model(read_model(source), archive)
    source.unlink()
    model = load_model(archive)
    with pytest.raises(Refused) as refused:
        model.with_vars({"choice": "blank", "caption": "revised"})
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.elements, issue.places, issue.message) == (
        "selection-finds-nothing",
        (),
        (),
        "with_vars value for $choice: a segment must name one carrier. Read $choice ('blank' from vars)",
    )


@pytest.mark.parametrize("rule", [False, True], ids=["body", "rule"])
@pytest.mark.parametrize("operand", ["bay/bay/fiber", "**/**/fiber", "**/bay/**/fiber"])
def test_one_address_reaches_one_carrier_through_several_walks(rule: bool, operand: str) -> None:
    base = """physical:
  a: {}
  b: {}
  bay:
    ends: [a, b]
    physical:
      bay:
        physical:
          fiber: {ends: [/a, /b], length: 9}
"""
    text, _ = course(base, repr(operand), rule=rule)
    table = build_model(read_document(text, name="nested.yaml")).physical
    assert table.address(table.rows(operand)) == ["bay/bay/fiber"]
    rows = table.rows("duct")
    assert table.column("segments").decode(rows) == [("bay/bay/fiber",)]
    assert table.effective("ends").value.decode(rows) == [("a", "b")]
    assert table.effective("length").value.decode(rows) == [9]


def test_recursive_segment_matches_are_distinct_within_each_holder() -> None:
    text = """physical:
  a: {}
  b: {}
  frame:
    count: 2
    ends: [a, b]
    physical:
      bay:
        physical:
          bay:
            physical:
              fiber: {ends: [/a, /b], length: 9}
      duct: {segments: ['**/bay/**/fiber']}
"""
    table = build_model(read_document(text, name="held.yaml")).physical
    rows = table.rows(["frame[1]/duct", "frame[2]/duct"])
    assert table.column("segments").decode(rows) == [
        ("frame[1]/bay/bay/fiber",),
        ("frame[2]/bay/bay/fiber",),
    ]
    assert table.effective("ends").value.decode(rows) == [("a", "b"), ("a", "b")]
    assert table.effective("length").value.decode(rows) == [9, 9]


@pytest.mark.parametrize("rule", [False, True], ids=["body", "rule"])
@pytest.mark.parametrize("branches", [("west", "north", "east"), ("east", "north", "west")])
def test_segment_refusal_lists_distinct_targets_in_table_order(rule: bool, branches: tuple[str, ...]) -> None:
    base = """physical:
  a: {}
  b: {}
  rack:
    ends: [a, b]
    physical:
"""
    for branch in branches:
        base += f"      {branch}: {{physical: {{fiber: {{ends: [/a, /b], length: 9}}}}}}\n"
    operand = "'rack/*/fiber'"
    text, path = course(base, operand, rule=rule)
    with pytest.raises(Refused) as refused:
        build_model(read_document(text, name="branches.yaml"))
    (issue,) = refused.value.refusals
    lines = text.splitlines()
    place = Place("branches.yaml", len(lines), lines[-1].index(operand) + 1, (*path, Index(0)))
    assert (issue.rule, issue.elements, issue.places) == (
        "names-two",
        ("rack/east/fiber", "rack/north/fiber"),
        (place,),
    )
