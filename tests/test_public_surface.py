"""The package exports exactly the documented names, each from its implementation."""

import re
from pathlib import Path
from types import ModuleType

import netlab_model as n
from netlab_model import _cost, _placement, _time, _time_cases  # pyright: ignore[reportPrivateUsage]

DOCS = Path(__file__).resolve().parents[1] / "docs"


def test_every_public_name_is_exported_on_purpose() -> None:
    public = {
        name
        for name, value in vars(n).items()
        if not name.startswith("_") and not isinstance(value, ModuleType)
    }
    assert public == set(n.__all__)
    assert len(n.__all__) == len(set(n.__all__))


def test_every_exported_name_is_documented() -> None:
    text = (DOCS / "results.md").read_text(encoding="utf-8") + (DOCS / "language.md").read_text(
        encoding="utf-8"
    )
    spans = " ".join(re.findall(r"`([^`\n]+)`", text))
    undocumented = [name for name in n.__all__ if not re.search(rf"\b{re.escape(name)}\b", spans)]
    assert undocumented == []


def test_an_operation_has_one_implementation() -> None:
    assert n.model_cost is _cost.model_cost
    assert not hasattr(_placement, "model_cost")
    assert not hasattr(_time, "detection_time") and not hasattr(_time, "mitigation_time")
    assert n.TimeRequest.detection_time is _time.TimeRequest.detection_time
    assert n.TimeCaseResolver.mitigation_time is _time_cases.TimeCaseResolver.mitigation_time
