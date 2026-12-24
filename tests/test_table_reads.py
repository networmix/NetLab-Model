"""Reads of one row and one value, link references and exact numbers."""

from fractions import Fraction

import pytest

import netlab_model as n

MODEL = n.build_model(
    {
        "network": {
            "nodes": {"a": {"attrs": {"site": "x"}}, "b": {}, "leaf": {"count": 2}},
            "links": {
                "ab": {"ends": ["b", "a"], "capacity": {"a": 3, "b": 5}},
                "up": {"ends": ["a", "leaf"], "capacity": 0.1},
            },
        },
        "demands": {"d": {"source": "a", "destination": "b", "rate": 4}},
        "questions": {"q": {"type": "placement", "demands": "d", "max_loss": 0}},
    }
)


def test_an_address_of_one_row_gives_it() -> None:
    links = MODEL.links
    assert links.row("ab") == links.addresses.index("ab")
    for address, rule in (("up", "names-two"), ("*", "names-two"), ("nowhere", "name-does-not-resolve")):
        with pytest.raises(n.Refused) as refused:
            links.row(address)
        assert [refusal.rule for refusal in refused.value.refusals] == [rule]


def test_a_value_is_the_one_the_model_uses() -> None:
    questions, nodes = MODEL.questions, MODEL.nodes
    q, a, b = questions.row("q"), nodes.row("a"), nodes.row("b")
    assert questions.value("type", q) == "placement"
    assert questions.value("max_loss", q) == 0
    # Declared, but written by no question of this model.
    assert questions.value("campaigns", q) is None
    assert nodes.value("attrs.site", a) == "x"
    assert nodes.value("attrs.site", b) is None
    assert nodes.value("attrs.rack", b) is None
    with pytest.raises(n.Refused, match="questions has no field 'max_los'"):
        questions.value("max_los", q)
    for row in (-1, 1, True):
        with pytest.raises(ValueError, match="position 0"):
            questions.value("type", row)


def test_a_reference_names_a_link_as_answers_do() -> None:
    links, nodes = MODEL.links, MODEL.nodes
    a, b = nodes.row("a"), nodes.row("b")
    ab, (first, second) = links.row("ab"), links.rows("up").tolist()
    assert links.reference(ab) == {"link": "ab"}
    assert links.reference(ab, a) == {"link": "ab", "from": "a"}
    assert links.reference(ab, b) == {"link": "ab", "from": "b"}
    assert links.reference(first) == {"link": "up", "ends": ("a", "leaf[1]")}
    assert links.reference(second, a) == {"link": "up", "from": "a", "to": "leaf[2]"}
    assert links.reference(second, nodes.row("leaf[2]")) == {"link": "up", "from": "leaf[2]", "to": "a"}
    with pytest.raises(ValueError, match="node row"):
        links.reference(second, b)


def test_a_number_is_read_and_written_exactly() -> None:
    assert n.model_number(0.1) == Fraction(1, 10)
    assert type(n.model_number(Fraction(4, 2))) is int
    assert type(n.model_number(2.0)) is int
    # The weight 2^-24 in its shortest decimal.
    assert n.model_number(2.0**-24) == Fraction("5.960464477539063e-08")
    for value, text in ((0.1, "0.1"), (Fraction(1, 10), "0.1"), (Fraction(-7, 3), "-7/3"), (20.0, "20")):
        assert n.number_text(value) == text


def test_a_flow_is_excused_when_a_whole_end_is_down() -> None:
    assert n.flow_excused((1,), (2, 3), {1})
    assert n.flow_excused(["a"], ["b", "c"], frozenset("bc"))
    assert not n.flow_excused((1, 4), (2, 3), {1, 2})
