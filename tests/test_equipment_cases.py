"""Check public behaviour for equipment, costs, plans and question types."""

from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import pytest
import test_fields_cases
from test_fields_cases import case_parameters, check_case

from netlab_model import Model, Refused, model_cost


def _cost_observation(model: Model, spec: dict[str, Any]) -> None:
    if "missing" in spec:
        with pytest.raises(Refused) as failure:
            model_cost(model)
        issues = failure.value.refusals
        assert all(issue.rule == "missing-fact" for issue in issues)
        assert len(issues) == len(spec["missing"])
        for name, fact in spec["missing"]:
            assert any(issue.elements == (name,) and fact in issue.message for issue in issues)
        return
    cost = model_cost(model)

    def link(row: int | None) -> list[str] | None:
        if row is None:
            return None
        member, a, b = (model.links.column(key).value_at(row) for key in ("member", "end_a", "end_b"))
        return [cast(str, member), cast(str, a), cast(str, b)]

    nodes, components, physical = model.nodes.addresses, model.components.addresses, model.physical.addresses

    def actual(key: str) -> Any:
        if key == "rows":
            return [
                [
                    r.level,
                    r.path,
                    r.platform_capex,
                    r.platform_power,
                    r.platform_power_max,
                    r.optics_capex,
                    r.optics_power,
                    r.optics_power_max,
                ]
                for r in cost.rows
            ]
        if key == "installed":
            return [
                [nodes[r.node], link(r.link), components[r.component], r.count, r.bom_count, r.by]
                for r in cost.installed
            ]
        if key == "apart":
            return [
                [
                    link(r.link),
                    nodes[r.node],
                    components[r.component],
                    r.count,
                    r.capex,
                    r.power,
                    r.power_max,
                ]
                for r in cost.apart
            ]
        if key == "physical":
            return [[physical[r.element], components[r.component], r.length, r.capex] for r in cost.physical]
        assert key in {"capex", "power", "power_max"}
        return getattr(cost, key)

    def compare(value: Any, expected: Any) -> None:
        if isinstance(value, dict) and isinstance(expected, dict):
            seen, wanted = cast(dict[str, Any], value), cast(dict[str, Any], expected)
            assert wanted.keys() <= seen.keys()
            for key, item in wanted.items():
                compare(seen[key], item)
        elif isinstance(value, list) and isinstance(expected, list):
            observed_rows, expected_rows = cast(list[Any], value), cast(list[Any], expected)
            assert len(observed_rows) == len(expected_rows), (observed_rows, expected_rows)
            for observed, expected_item in zip(observed_rows, expected_rows, strict=True):
                compare(observed, expected_item)
        elif isinstance(value, (int, float, Fraction)) and not isinstance(value, bool):
            assert not isinstance(expected, bool), (value, expected)
            assert Fraction(value) == Fraction(cast(str | int | float | Fraction, expected)), (
                value,
                expected,
            )
        else:
            assert value == expected, (value, expected)

    for key, expected in spec.items():
        compare(actual(key), expected)


@pytest.mark.parametrize("case", case_parameters("equipment"))
def test_equipment_case(case: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = test_fields_cases._observation  # pyright: ignore[reportPrivateUsage]

    def observe(
        model: Model, operation: str, spec: Any, texts: Any, route: str, *, ordered: bool = False
    ) -> None:
        if operation == "cost":
            if "refused" in spec:
                with pytest.raises(Refused) as failure:
                    model_cost(model)
                texts.check_refusals(failure.value, spec["refused"], route)
            else:
                _cost_observation(model, spec)
        else:
            original(model, operation, spec, texts, route, ordered=ordered)

    monkeypatch.setattr(test_fields_cases, "_observation", observe)
    check_case(case, tmp_path)
