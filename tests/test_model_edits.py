"""A model editor uses checked references and compares effective facts."""

import netlab_model as n


def test_node_name_occurrences_have_different_meanings() -> None:
    def model(name: str, role: str) -> n.Model:
        return n.build_model(
            {
                "network": {
                    "nodes": {name: {"attrs": {"role": role, "kind": "A"}}, "B": {}},
                    "links": {"wire": {"ends": [name, "B"], "capacity": {name: 10, "B": 20}}},
                },
                "questions": {"placement": {"type": "placement"}},
            }
        )

    before, after = model("A", "A"), model("X", "A")
    found = n.references(before, "nodes", "A")
    assert any(item.form == "literal" and item.place.key_path[-1] == n.Index(0) for item in found)
    assert any(item.form == "key" and item.place.key_path[-2:] == ("capacity", "A") for item in found)
    assert all("attrs" not in item.place.key_path for item in found)
    actual = n.changes(before, after)
    assert any(item.kind == "nodes" and item.address == "A" and item.status == "removed" for item in actual)
    assert all(item.kind != "questions" for item in actual)
    assert n.changes(after, model("X", "X"))


def test_mesh_demand_has_an_address_in_the_source() -> None:
    model = n.build_model(
        {
            "network": {"nodes": {"A": {}, "B": {}}, "links": {"l": {"ends": ["A", "B"], "capacity": 10}}},
            "demands": {"d": {"source": "A", "destination": "B", "rate": 1}},
            "domains": {
                "AS": {
                    "nodes": "**",
                    "meshes": {"d": {"demands": "d", "routing": "distributed_te", "count": 1}},
                }
            },
        }
    )
    refs = n.references(model, "demands", "d")
    assert any(ref.place.key_path[-3:] == ("meshes", "d", "demands") for ref in refs)
    assert not any(ref.place.key_path[-2:] == ("meshes", "d") for ref in refs)


def test_gate_names_the_group_without_referring_to_its_question_type():
    from test_gate_values import gated

    model = n.build_model(gated())
    refs = n.references(model, "questions", "safe")
    assert [(ref.form, ref.place.key_path) for ref in refs if ref.field == "gate"] == [
        ("literal", ("maintenance", "push", "gate", n.Index(0)))
    ]
    assert not any(ref.field == "gate" for ref in n.references(model, "questions", "safe/fit"))


def test_a_selector_can_reach_generated_members():
    model = n.build_model(
        {
            "network": {"nodes": {"A": {"count": 2}}},
            "domains": {"net": {"nodes": "**"}},
        }
    )
    address = model.nodes.addresses[-1]
    result = n.references(model, "nodes", address)
    assert any(ref.form == "selector" and ref.place.key_path == ("domains", "net", "nodes") for ref in result)
    assert any(ref.form == "generated" and ref.field == "address" for ref in result)
