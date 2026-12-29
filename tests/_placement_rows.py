"""Edit projected placement rows in tests of semantic validation."""

from copy import deepcopy
from typing import Any

import netlab_model as n
from netlab_model._placement_document import pack_case


def rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    answer = document["answers"][0]
    cases = answer["result"]["studies"][0]["cases"]
    if answer["result"]["kind"] != "placement":
        return cases
    return [n.unfold_case(answer, 0, index) for index in range(len(cases))]


def with_rows(document: dict[str, Any], cases: list[dict[str, Any]]) -> dict[str, Any]:
    document = deepcopy(document)
    result = document["answers"][0]["result"]
    study = result["studies"][0]
    study["cases"] = deepcopy(cases)
    if result["kind"] != "placement":
        return document
    selected = [case["index"] for case in cases if isinstance(case.get("selected_loads"), list)]
    if selected:
        study["selected_cases"] = selected
    else:
        study.pop("selected_cases", None)
    control = None
    for case in study["cases"]:
        pack_case(case, study["registry"], control, None)
        if case["index"] == 0:
            control = case["readings"]
    return document
