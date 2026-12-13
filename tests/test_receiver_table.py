"""Run the receiver table against independent small population and address fixtures."""

import numpy as np
import pytest

from netlab_model._columns import Column, PlaceIndex, flags, references
from netlab_model._field_rules import receiver
from netlab_model._layout import Population, RowsFill
from netlab_model._members import Axis, MemberSpace
from netlab_model._records import Entry, Place, Refusal, producer_entry
from netlab_model._schema import receiver_paths
from netlab_model._sections import _reference_block  # pyright: ignore[reportPrivateUsage]

FORMS = (
    "literal",
    "root",
    "index",
    "slice",
    "bound-index",
    "bound-name",
    "star",
    "recursive",
    "nested",
    "match-tag",
)


@pytest.mark.parametrize("field", tuple(path for path in receiver_paths() if receiver(*path) is not None))
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("holder_form", ("root", "count", "expand"))
def test_receiver_uses_its_scope_and_population(field: tuple[str, str], form: str, holder_form: str) -> None:
    position = receiver(*field)
    assert position is not None
    target = position.target
    place = Place("<test>")
    index = PlaceIndex([place.source])
    empty = Entry({}, place)
    fill = RowsFill(index, "link_members" if target == "links" else target)
    for name, size in (("p", 2), ("u", 1), ("z", 1)):
        fill.add(name, None, size, size > 1, empty, {})

    parent = None
    holder_names: tuple[str, ...] = ()
    if holder_form != "root" and target != "links":
        if holder_form == "expand":
            axis = Axis(("east", "west"), np.arange(2), None)
            parent = fill.add("h", None, 2, True, empty, {}, space=MemberSpace(("region",), (axis,)))
            holder_names = ("h[east]", "h[west]")
        else:
            parent = fill.add("h", None, 2, True, empty, {})
            holder_names = ("h[1]", "h[2]")
        for name, size in (("p", 2), ("u", 1), ("z", 1)):
            fill.add(name, parent, size, size > 1, empty, {})

    layout = fill.layout()
    columns: dict[str, Column] = {}
    if target == "links":
        columns["member"] = references(layout.order, layout.order, "links", layout.addresses)
        columns["forwards"] = flags(np.ones(len(layout.order), dtype=np.bool_), layout.order)
    if target == "domains":
        columns["failure"] = flags(np.ones(len(layout.order), dtype=np.bool_), layout.order)
    table = fill.freeze(layout, columns)
    tables = {target: table}
    children = ("p[1]", "p[2]", "u", "z")
    base: set[str] = set(children)
    rooted = base | set(holder_names) | {f"{name}/{item}" for name in holder_names for item in children}

    value: object
    selected: set[str]
    explicit_root = form == "root"
    if form in {"root", "index"}:
        value, selected = ("/p[1]" if explicit_root else "p[1]"), {"p[1]"}
    elif form in {"literal", "slice", "nested"}:
        value = {"literal": "p", "slice": "p[1..2]", "nested": {target: "p"}}[form]
        selected = {"p[1]", "p[2]"}
    elif form == "bound-index":
        value, selected = "p[$k]", set()
    elif form == "bound-name":
        value, selected = "$k", set()
    elif form == "match-tag":
        value, selected = {target: "p", "match": {"attrs.present": {"exists": False}}}, {"p[1]", "p[2]"}
    elif form == "star":
        value, selected = "*", base | set(holder_names)
    else:
        value, selected = "**", rooted

    bindings = (1, 2) if form != "bound-name" else ("u", "z")
    space = MemberSpace(("k",), (Axis(bindings, np.arange(2), None),))
    writer = Population("w", 0, 2 * max(1, len(holder_names)), 2, True, parent, empty, {}, space=space)
    issues: list[Refusal] = []
    entry = producer_entry(value, place, issues)
    assert not issues
    rows = _reference_block(writer, position, entry, tables, {target: fill}, {target: layout})
    use_holder = position.scope == "holder" and bool(holder_names) and not explicit_root

    expected: list[set[str]] = []
    for i in range(writer.size):
        if form == "bound-index":
            choices = {f"p[{i % 2 + 1}]"}
        elif form == "bound-name":
            choices = {str(bindings[i % 2])}
        elif use_holder and form in {"star", "recursive"}:
            choices = base
        else:
            choices = selected
        if use_holder:
            owner = holder_names[i // 2]
            names = {f"{owner}/{item}" for item in choices}
            if form == "recursive" and position.population != "leaves":
                names.add(owner)
        else:
            names = (
                choices - set(holder_names)
                if form == "recursive" and position.population == "leaves"
                else choices
            )
        expected.append(names)

    actual = [rows] * writer.size if rows.ndim == 1 else list(rows)
    assert [set(table.address(row[row >= 0])) for row in actual] == expected
