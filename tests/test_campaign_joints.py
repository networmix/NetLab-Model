"""Where campaigns meet what nodes require and outages that are announced."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from _case_labels import case_labels

import netlab_model as n


def network() -> dict[str, Any]:
    """`x` needs one of the feeds A and B and joins `a` to `b`. A campaign takes both its links from 10 to 20.

    A thin link `ab` of 4 goes around `x`. Feed A is out over [1, 6), which is known from 0 on.
    """
    return {
        "units": {"rate": "Gb/s", "time": "s", "resolution": 1},
        "physical": {
            "A": {},
            "B": {},
            "p": {},
            "q": {},
            "c1": {"ends": ["p", "q"]},
            "c2": {"ends": ["p", "q"]},
        },
        "network": {
            "nodes": {
                "a": {"location": "p"},
                "b": {},
                "x": {"location": "q", "requires": {"min_up": [{"physical": ["A", "B"], "limit": 1}]}},
            },
            "links": {
                "ax": {"ends": ["a", "x"], "capacity": 10, "via": {"c1": 1, "c2": 1}},
                "xb": {"ends": ["x", "b"], "capacity": 10},
                "ab": {"ends": ["a", "b"], "capacity": 4, "metric": 5},
            },
        },
        "rules": [{"nodes": "**", "set": {"detection_time": 0}}],
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 12}},
        "failures": {
            "a-out": {"physical": "A"},
            "b-out": {"physical": "B"},
            "cable": {"physical": "c1"},
            "fast": {"links": ["ax", "xb"], "match": {"capacity": 20}, "any": "all"},
        },
        "maintenance": {
            "swap": {
                "duration": 4,
                "phases": [{"effect": "down"}],
                "require": {"min_up": "100%"},
                "gate": ["safe"],
            },
            "feed": {"select": {"physical": "B"}, "duration": 4, "phases": [{"effect": "down"}]},
        },
        "campaigns": {
            "up": {
                "select": {"links": ["ax", "xb"]},
                "set": {"capacity": 20},
                "start": 0,
                "stages": [{"first": "100%", "order": ["name"]}],
                "via": ["swap"],
            }
        },
        "questions": {
            "safe": {"questions": {"fit": {"type": "placement", "demands": "d", "max_loss": 0}}},
            "cuts": {"type": "placement", "demands": "d", "failures": ["a-out", "cable"]},
            "q": {
                "type": "loss_over_time",
                "demands": "d",
                "horizon": 100,
                "campaigns": ["up"],
                "maintenance": ["feed"],
                "outages": [
                    {"failures": "a-out", "start": 1, "end": 6, "notice": 3},
                    {"failures": "b-out", "start": 4, "end": 8},
                    {"failures": "cable", "start": 2},
                    {"failures": "fast", "while": "matches"},
                ],
            },
        },
    }


class Run:
    """The request with its parts by name."""

    def __init__(self) -> None:
        self.model = n.build_model(network())
        self.request = n.ask(self.model, "q")
        assert self.request.time is not None
        self.time = self.request.time
        self.resolver = n.TimeCaseResolver(self.model)
        self.a_out, self.b_out, self.cable = self.time.outages
        self.links = {name: int(self.model.links.rows((name,))[0]) for name in ("ax", "xb", "ab")}
        plans = {plan.name: plan.tasks for plan in self.time.maintenance}
        (self.feed,) = plans["feed"]
        self.swap = {
            str(self.model.links.addresses[self.time.targets[task.target].row]): task
            for task in plans["swap"]
            if task.target is not None
        }

    def names(self, state: n.EffectiveTimeCase) -> tuple[list[str], list[str]]:
        model, failures = self.model, state.failures
        return model.nodes.address(failures.nodes), model.links.address(failures.links)

    def capacities(self, request: n.Request) -> dict[str, n.Number]:
        network = request.network
        names = self.model.links.address(network.link_rows)
        return {name: network.capacity.from_a.value_at(i) for i, name in enumerate(names)}


def test_a_node_without_power_keeps_the_capacity_of_its_links() -> None:
    run = Run()
    fast = [(run.links["ax"], 20)]
    # Work on feed B while A is out takes `x`, and with it both links, whatever capacity they have.
    dark = run.resolver.resolve((run.a_out,), tasks=[(run.feed, 0)], capacities=fast)
    assert run.names(dark) == (["x"], ["ax", "xb"])
    assert dark.capacities == ((run.links["ax"], 20),)
    assert dark != run.resolver.resolve((run.a_out,), tasks=[(run.feed, 0)])
    # Power is back: the new capacity is still there, and a cut circuit takes half of it.
    lit = run.resolver.resolve((run.cable,), tasks=[(run.feed, 0)], capacities=fast)
    assert run.names(lit) == ([], [])
    assert n.case_capacities(
        run.request.model, run.request.network, lit.failures.circuits, lit.capacities
    ) == {run.links["ax"]: (10, 10)}


def test_a_gate_question_adds_its_failures_to_the_power_and_the_capacity_of_the_state() -> None:
    run = Run()
    base = run.resolver.resolve((), tasks=[(run.feed, 0)], capacities=[(run.links["ax"], 20)])
    request = n.ask(run.model, "cuts", base=base)
    assert run.capacities(request) == {"ax": 20, "xb": 10, "ab": 4}
    found: dict[str, tuple[list[str], dict[int, Any]]] = {}
    for study in request.studies:
        for case, causes in enumerate(case_labels(request.model, study.cases)):
            if causes:
                circuits = study.cases.circuits[case]
                nodes = run.model.nodes.address(study.cases.nodes.targets_at(case))
                found[str(study.name)] = (
                    nodes,
                    dict(n.case_capacities(request.model, request.network, circuits)),
                )
    # With B under work the loss of A alone takes `x`. The cable takes half of the 20.
    assert found == {"a-out": (["x"], {}), "cable": ([], {run.links["ax"]: (10, 10)})}


def test_a_known_repair_brings_the_question_back() -> None:
    run = Run()
    swap = run.swap["ax"]
    assert (run.a_out.known_from, run.a_out.end, run.b_out.known_from) == (0, 6, None)
    # Both feeds are out: `x` is down with its links, so the work on `ax` changes nothing.
    assert run.resolver.failed(swap, (run.a_out, run.b_out))
    both = run.resolver.resolve((run.a_out, run.b_out), tasks=[(swap, 0)])
    assert both.failures == run.resolver.resolve((run.a_out, run.b_out)).failures
    # After the announced end of A only the work keeps `ax` down, although B is still out.
    assert not run.resolver.failed(swap, (run.b_out,))
    after = run.resolver.resolve((run.b_out,), tasks=[(swap, 0)])
    assert run.names(after) == ([], ["ax"])
    # A forecast past the end of the work has the new capacity, and the question on it reads that.
    done = run.resolver.resolve((run.b_out,), capacities=[(run.links["ax"], 20)])
    assert run.capacities(n.ask(run.model, "safe/fit", base=done, at=6)) == {"ax": 20, "xb": 10, "ab": 4}


def test_a_failure_by_capacity_and_a_node_without_power_do_not_hide_each_other() -> None:
    run = Run()
    (field,) = run.time.fields
    fast = {str(run.time.targets[fault.target].name): fault for fault in run.request.run_value_faults(0, 0)}
    assert set(fast) == {"ax", "xb"}
    assert all(fault.carriers == {(field.values.index(20),)} for fault in fast.values())
    ax = fast["ax"].at(Fraction(5), Fraction(100))
    dark = (run.a_out, run.b_out)
    swap, installed = run.swap["ax"], [(run.links["ax"], 20)]
    # The value of the link stands while its node has no power, so the failure holds and outlives the outage.
    assert run.names(run.resolver.resolve((*dark, ax), capacities=installed)) == (["x"], ["ax", "xb"])
    assert run.names(run.resolver.resolve((run.b_out, ax), capacities=installed)) == ([], ["ax"])
    # Work that replaces the value forgives the failure by value, not the missing power.
    (group,) = {bound.name for bound in swap.bounds}
    assert group == "min_up"
    assert not run.resolver.unmet(swap, (run.b_out, ax), replacing=(ax,))
    assert run.resolver.unmet(swap, (run.b_out, ax))
    assert run.resolver.unmet(swap, (*dark, ax), replacing=(ax,))


def test_rules_for_one_node_leave_the_feeds_of_a_family_bound() -> None:
    doc = network()
    doc["physical"]["f"] = {"count": 2}
    doc["network"]["nodes"]["leaf"] = {
        "expand": {"vars": [{"i": [1, 2]}]},
        "requires": {"min_up": [{"physical": "f[$i]", "limit": 1}]},
    }
    need = {"min_up": [{"physical": "A", "limit": 1}]}
    for rule in ({"requires": need}, {"requires.min_up": need["min_up"]}):
        doc["rules"] = [{"nodes": "**", "set": {"detection_time": 0}}, {"nodes": "b", "set": rule}]
        doc["failures"]["f1"] = {"physical": "f[1]"}
        doc["questions"]["one"] = {"type": "placement", "demands": "d", "failures": ["f1", "a-out"]}
        model = n.build_model(doc)
        fallen = {
            str(study.name): model.nodes.address(study.cases.nodes.targets_at(len(study.cases.causes) - 1))
            for study in n.ask(model, "one").studies
        }
        assert fallen == {"f1": model.nodes.address(model.nodes.rows(("leaf",)))[:1], "a-out": ["b"]}
