"""Run the statement-derived field cases through the public model API."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from _case_labels import case_labels, trace_labels
from _unwritten_states import check_unwritten_states
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from netlab_model import (
    Absent,
    BoundTable,
    Index,
    MissingInput,
    Model,
    Place,
    Refusal,
    Refused,
    State,
    Table,
    ask,
    build_model,
    build_results,
    load_model,
    read_model,
    save_model,
    select,
    view_digest,
    write_model,
)
from netlab_model._columns import Ints
from netlab_model._records import KeyPath, parse_document, plain_value

_DATA = Path(__file__).parent / "data"
_LocatedPath = tuple[str, int, int, str]


def case_parameters(subject: str) -> list[Any]:
    cases = cast(list[dict[str, Any]], yaml.safe_load((_DATA / f"cases-{subject}.yaml").read_text())["cases"])
    return [pytest.param(case, id=case["id"]) for case in cases]


def _same_places(
    actual: list[_LocatedPath] | tuple[_LocatedPath, ...],
    expected: list[set[_LocatedPath]],
    *,
    distinct_marks: bool = False,
) -> bool:
    observed = set(actual)
    if not observed <= set().union(*expected):
        return False
    if not distinct_marks:
        return all(observed & marks for marks in expected)
    return all(len(observed & marks) == count for marks, count in Counter(map(frozenset, expected)).items())


def _key_path(path: KeyPath) -> str:
    return "/".join(f"[{step.position}]" if isinstance(step, Index) else str(step) for step in path)


def _yaml_marks(raw: str) -> dict[str, set[tuple[int, int]]]:
    """Index source marks directly from the YAML syntax, before product validation."""
    result: dict[str, set[tuple[int, int]]] = {}

    def mark(node: Node, paths: tuple[str, ...]) -> None:
        for path in paths:
            result.setdefault(path, set()).add((node.start_mark.line + 1, node.start_mark.column + 1))
        if isinstance(node, MappingNode):
            for key, child in node.value:
                assert isinstance(key, ScalarNode)
                steps = key.value.split(".")
                spellings = dict.fromkeys(
                    (key.value, *("/".join(steps[:i]) for i in range(1, len(steps) + 1)))
                )
                mark(child, tuple(f"{path}/{step}".lstrip("/") for path in paths for step in spellings))
        elif isinstance(node, SequenceNode):
            for i, child in enumerate(node.value):
                mark(child, tuple(f"{path}/[{i}]".lstrip("/") for path in paths))

    if root := yaml.compose(raw):
        mark(root, ("",))
    return result


def _document(text: str) -> dict[str, object]:
    refusals: list[Refusal] = []
    entry = parse_document(text.encode(), "<fixture>", refusals)
    if refusals:
        if all(
            item.rule in {"null", "too-deep"}
            or item.missing_rule
            in {
                "a key that is not text where a name is due",
                "a scalar other than text, a boolean or a finite number",
            }
            for item in refusals
        ):
            return cast(dict[str, object], yaml.safe_load(text))
        raise Refused(refusals)
    return cast(dict[str, object], plain_value(entry))


def _reverse_rules(text: str) -> tuple[str, int]:
    if "rules" not in text:
        return text, 0
    root = yaml.compose(text)
    if isinstance(root, MappingNode):
        for key, node in root.value:
            if isinstance(key, ScalarNode) and key.value == "rules" and isinstance(node, SequenceNode):
                if len(node.value) > 1:
                    node.value.reverse()
                    return yaml.serialize(root), len(node.value)  # pyright: ignore[reportUnknownMemberType]
    return text, 0


@dataclass(frozen=True)
class _Texts:
    docs: tuple[str, ...]
    order: tuple[int, ...]
    directory: Path
    reversed_rules: int = 0
    result_docs: int = 0

    def file(self, index: int) -> Path:
        return self.directory / ("doc1.yaml" if index == 0 else f"lib{index}.yaml")

    def source(self, index: int, route: str) -> str:
        return str(self.file(index)) if route != "records" else f"<records#{self.order.index(index) + 1}>"

    def located(self, named: str, route: str) -> set[_LocatedPath]:
        number, path = named.split(":", maxsplit=1)
        if number.startswith("res"):
            ordinal = int(number.removeprefix("res"))
            assert 1 <= ordinal <= self.result_docs
            return {(f"<results#{ordinal}>", 0, 0, path)}
        index = int(number.removeprefix("lib")) if number.startswith("lib") else int(number) - 1
        if index == 0 and self.reversed_rules and path.startswith("rules/["):
            item, end, rest = path.removeprefix("rules/[").partition("]")
            assert end
            path = f"rules/[{self.reversed_rules - int(item) - 1}]{rest}"
        marks = {(0, 0)}
        if route != "records":
            candidates = _yaml_marks(self.docs[index])
            marks = candidates.get(path, set())
            if not marks:
                # A synthesized map can take the mark of a written child.
                marks = {
                    mark
                    for key, values in candidates.items()
                    if key.startswith(path + "/")
                    for mark in values
                }
            if not marks and "/" in path:
                # A missing field is placed at the containing record, with its own key path.
                marks = candidates.get(path.rsplit("/", 1)[0], set())
            assert marks, (named, path)
        return {(self.source(index, route), line, column, path) for line, column in marks}

    def run(self, route: str) -> Model:
        if route == "stored":
            return self.reload(self.run("files"))
        if route == "files":
            self.directory.mkdir(parents=True, exist_ok=True)
            for index in self.order:
                self.file(index).write_text(self.docs[index], encoding="utf-8")
            return read_model(self.file(0), libraries=[self.file(index) for index in self.order[1:]])
        documents = [_document(self.docs[index]) for index in self.order]
        model = build_model(documents[0], libraries=documents[1:])
        check_unwritten_states(model)
        return model

    def reload(self, model: Model) -> Model:
        path = self.directory / "model.stored"
        save_model(model, path)
        return load_model(path)

    def check_refusals(self, error: Refused, specs: list[dict[str, Any]], route: str) -> None:
        order = {self.source(index, route): position for position, index in enumerate(self.order)}
        order.update({f"<results#{i}>": len(self.order) + i for i in range(1, self.result_docs + 1)})

        def place_order(place: Place) -> tuple[int, int, int, tuple[tuple[int, int | float | str], ...]]:
            path = tuple(
                (2, step.position)
                if isinstance(step, Index)
                else (1, step)
                if isinstance(step, str)
                else (0, step)
                for step in place.key_path
            )
            return order[place.source], place.line, place.column, path

        def signature(refusal: Refusal) -> tuple[object, ...]:
            first = place_order(refusal.places[0])[:3] if refusal.places else ()
            return first, refusal.rule, tuple(map(place_order, refusal.places[1:])), refusal.message

        def observed(refusal: Refusal) -> tuple[str, tuple[_LocatedPath, ...], tuple[str, ...]]:
            return (
                refusal.rule,
                tuple(
                    (place.source, place.line, place.column, _key_path(place.key_path))
                    for place in refusal.places
                ),
                refusal.elements,
            )

        actual = list(error.refusals)
        summary = [observed(issue) for issue in actual]
        assert actual == sorted(actual, key=signature), summary
        for issue in actual:
            assert issue.places == tuple(sorted(issue.places, key=place_order)), summary
        if route == "records":
            # Records have no lines, so one message at one key path is one fault.
            specs = [spec for i, spec in enumerate(specs) if "say" not in spec or spec not in specs[:i]]
        for spec in sorted(specs, key=lambda item: "elements" not in item):
            expected = spec["at"] if route == "records" else spec.get("file_at", spec["at"])
            places = [self.located(located, route) for located in expected]
            for index, issue in enumerate(actual):
                rule, sites, elements = observed(issue)
                if rule != spec["rule"] or not _same_places(sites, places, distinct_marks=route != "records"):
                    continue
                if "elements" in spec and elements != tuple(spec["elements"]):
                    continue
                if "say" in spec and spec["say"] not in issue.message:
                    continue
                actual.pop(index)
                break
            else:
                raise AssertionError(f"expected {spec}; received {summary}") from error
        assert not actual, f"extra refusals: {[observed(issue) for issue in actual]}"


def _typed(value: Any) -> object:
    if isinstance(value, Mapping):
        leaves = cast(Mapping[object, object], value)
        return {(type(key), key): _typed(child) for key, child in leaves.items()}
    if isinstance(value, (tuple, list)):
        return tuple(_typed(child) for child in cast(list[object], value))
    if isinstance(value, Absent):
        return "absent"
    if isinstance(value, float):
        return False, Fraction(value)
    return (type(value) is bool, value)


def _row(model: Model, table: Table, address: str, ends: list[str] | None) -> int:
    if ends is None:
        rows = table.rows([address])
    else:
        assert table is model.links
        left, right = ends
        rows = model.links.link_rows([(address, left, right)])
    assert len(rows) == 1, (table.kind, address, table.address(rows))
    return int(rows[0])


def _written_model(model: Model, directory: Path, spec: dict[str, Any] | None = None) -> Model:
    text = write_model(model)
    if spec is not None and (stated := spec.get("at")):
        value = _written_value(_document(text), tuple(stated["path"]))
        assert _typed(value) == _typed(stated["value"]), (value, stated)
    assert spec is None or spec["reread"] == "equal"
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / "written.yaml"
    file.write_text(text, encoding="utf-8")
    reread = read_model(file)
    assert reread == model
    return reread


def _written_value(value: Any, path: tuple[object, ...]) -> Any:
    if not path:
        return value
    key = path[0]
    if isinstance(value, list):
        assert isinstance(key, int)
        return _written_value(value[key], path[1:])
    for length in range(1, len(path) + 1):
        spelling = key if length == 1 else ".".join(map(str, path[:length]))
        if spelling in value:
            try:
                return _written_value(value[spelling], path[length:])
            except KeyError:
                continue
    raise KeyError(path)


def _assert_targets(
    model: Model, kind: str, rows: Ints | tuple[int, ...], expected: list[Any], *, ordered: bool = False
) -> None:
    if expected and isinstance(expected[0], list):
        assert kind == "links"
        member, left, right = (
            cast(list[str], model.links.column(name).decode(rows)) for name in ("member", "end_a", "end_b")
        )
        actual = [(name, *sorted((a, b))) for name, a, b in zip(member, left, right, strict=True)]
        wanted = [(name, *sorted((a, b))) for name, a, b in expected]
        assert actual == wanted if ordered else sorted(actual) == sorted(wanted), (actual, wanted)
    else:
        actual = model.tables()[kind].address(rows)
        assert actual == expected, (actual, expected)


def _assert_studies(model: Model, studies: Sequence[Any], expected: Sequence[dict[str, Any]]) -> None:
    for study, spec in zip(studies, expected, strict=True):
        assert study.name == spec["name"]
        if "kind" in spec:
            assert study.kind == spec["kind"]
        if "cases" not in spec:
            continue
        cases = study.cases
        assert cases is not None
        assert len(cases.nodes.state) == len(cases.links.state) == len(spec["cases"])
        for row, wanted in enumerate(spec["cases"]):
            for kind in ("nodes", "links"):
                if kind in wanted:
                    rows = getattr(cases, kind).targets_at(row)
                    _assert_targets(model, kind, rows, wanted[kind], ordered=True)
            if "circuits" in wanted:
                actual = [
                    {
                        "link": model.links.address([link])[0],
                        "carrier": model.physical.address([carrier])[0],
                        "down": int(count),
                    }
                    for link, carrier, count in cases.circuits[row]
                ]
                assert actual == wanted["circuits"]
            if "chance" in wanted:
                assert cases.chances[row] == Fraction(wanted["chance"])
            if "occurrences" in wanted:
                assert cases.occurrences[row] == wanted["occurrences"]
            if "causes" in wanted:
                assert _typed(case_labels(model, cases)[row]) == _typed(wanted["causes"])
            if "trace" in wanted:
                assert _typed(trace_labels(model, cases)[row]) == _typed(wanted["trace"])


def _assert_table(model: Model, table: BoundTable, spec: dict[str, Any], texts: _Texts, route: str) -> None:
    for name in ("name", "digest", "producer"):
        if name in spec:
            assert getattr(table, name) == spec[name], (name, getattr(table, name))
    if "failed_nodes" in spec:
        assert model.nodes.address(table.capture.down.nodes) == spec["failed_nodes"]
    if "failed_links" in spec:
        _assert_targets(model, "links", table.capture.down.links, spec["failed_links"], ordered=True)
    if "keys" in spec:
        actual: list[list[object]] = []
        for key, wanted in zip(table.keys, spec["keys"], strict=True):
            if key.action == "next_hops":
                target: object = [_link_name(model, link) for link in key.hops]
            elif key.action == "hand_to":
                assert key.hand_to is not None
                target = model.domains.address([key.hand_to])[0]
            else:
                target = []
            actual.append(
                [
                    model.nodes.address([key.node])[0],
                    model.domains.address([key.domain])[0],
                    model.nodes.address([key.destination])[0],
                    key.action,
                    target,
                ]
            )
            if len(wanted) == 6:
                actual[-1].append(
                    [
                        [model.nodes.address([node])[0], model.domains.address([domain])[0]]
                        for node, domain in key.onward
                    ]
                )
        assert actual == spec["keys"], actual


def _link_name(model: Model, row: int) -> str | list[str]:
    member = model.links.address([row])[0]
    if len(model.links.rows([member])) == 1:
        return member
    left = cast(str, model.links.column("end_a").value_at(row))
    right = cast(str, model.links.column("end_b").value_at(row))
    return [member, left, right]


def _refusal_word(word: str) -> str:
    return "missing-rule" if word == "not-said" else word


def _pairs_observation(model: Model, spec: dict[str, Any], texts: _Texts, route: str) -> None:
    request = ask(model, spec["question"])
    q = None if spec.get("q") is None else Fraction(spec["q"])

    def read(name: str) -> Any:
        pairs = cast(Any, request).pairs
        method = getattr(pairs, name)
        return method() if q is None else method(q)

    if "not_specified" in spec:
        with pytest.raises(Refused) as error:
            read("units")
        expected = spec["not_specified"]
        assert error.value.refusals[0].rule == _refusal_word(expected["reason"])
        if "elements" in expected:
            assert error.value.refusals[0].elements == tuple(expected["elements"]), error.value.refusals[
                0
            ].elements
        return
    if "missing_input" in spec:
        with pytest.raises(MissingInput) as missing:
            read("units")
        assert list(missing.value.names) == spec["missing_input"], missing.value.names
        return
    if "refused" in spec:
        with pytest.raises(Refused) as refused:
            read("units")
        texts.check_refusals(refused.value, spec["refused"], route)
        return
    pairs = cast(Any, request).pairs
    units = read("units")
    if "pairs" in spec:
        actual = [
            {
                "demand": model.demands.address([int(demand)])[0],
                "source": model.nodes.address([int(source)])[0],
                "target": model.nodes.address([int(target)])[0],
                "branch": list(branch),
                "units": int(unit),
            }
            for demand, source, target, branch, unit in zip(
                pairs.demand, pairs.source, pairs.target, pairs.branch, units, strict=True
            )
        ]
        assert _typed(actual) == _typed(spec["pairs"]), actual
    if "demands" in spec:
        addresses = list(model.demands.address(request.demands.rows))
        demand_units, discarded = read("demand_units"), read("discarded")
        for address, wanted in spec["demands"].items():
            row = addresses.index(address)
            observed = {
                "units": int(demand_units[row]),
                "discarded": int(discarded[row]),
                "reason": pairs.reasons[row],
            }
            assert observed == wanted, (address, observed)


def _digest_observation(model: Model, spec: dict[str, Any], texts: _Texts, route: str) -> None:
    if "not_specified" in spec:
        expected = spec["not_specified"]
        with pytest.raises(Refused) as error:
            view_digest(model)
        issue = error.value.refusals[0]
        assert issue.rule == _refusal_word(expected["reason"])
        actual = [(p.source, p.line, p.column, _key_path(p.key_path)) for p in issue.places]
        sites = [texts.located(site, route) for site in expected.get("at", ())]
        assert _same_places(actual, sites, distinct_marks=route != "records"), (actual, sites)
    elif "value" in spec:
        actual = view_digest(model)
        assert actual == spec["value"], (actual, spec["value"])
    else:
        other = tuple(cast(list[str], spec["texts"]))
        alternative = _Texts(other, tuple(range(len(other))), texts.directory / "other")
        assert (view_digest(model) == view_digest(alternative.run(route))) is spec["equal"]


def _observation(
    model: Model, operation: str, spec: Any, texts: _Texts, route: str, *, ordered: bool = False
) -> None:
    offered = spec.get("results", ()) if operation == "ask" else ()
    if offered:
        texts = replace(texts, result_docs=len(offered))
    if operation == "reports":
        # These inputs check only that the model exposes no reports attribute.
        assert not hasattr(model, "reports")
        return
    if operation == "digest":
        _digest_observation(model, spec, texts, route)
        return
    tables = model.tables()
    if operation == "ask":
        target = spec["question"]

        def request_for_case() -> Any:
            return ask(model, target, results=tuple(build_results(_document(text)) for text in offered))

        if "missing_input" in spec:
            with pytest.raises(MissingInput) as missing:
                request_for_case()
            assert list(missing.value.names) == spec["missing_input"], missing.value.names
            return
        if "not_specified" in spec:
            with pytest.raises(Refused) as error:
                request_for_case()
            expected = spec["not_specified"]
            assert error.value.refusals[0].rule == _refusal_word(expected["reason"])
            if "elements" in expected:
                assert error.value.refusals[0].elements == tuple(expected["elements"]), error.value.refusals[
                    0
                ].elements
        elif "refused" in spec:
            with pytest.raises(Refused) as refused:
                request_for_case()
            texts.check_refusals(refused.value, spec["refused"], route)
        else:
            request = request_for_case()
            assert request.model is model
            outcome = spec["request"]
            if "demands" in outcome:
                assert model.demands.address(request.demands.rows) == outcome["demands"]
            if "studies" in outcome:
                _assert_studies(model, request.studies, outcome["studies"])
            if "solver" in outcome:
                assert request.solver == outcome["solver"], request.solver
            if "table" in outcome:
                assert isinstance(request.forwarding, BoundTable)
                _assert_table(model, request.forwarding, outcome["table"], texts, route)
        return
    if operation == "pairs":
        _pairs_observation(model, spec, texts, route)
        return
    if operation == "eq":
        other = tuple(cast(list[str], spec["texts"]))
        opposite = _Texts(other, tuple(range(len(other))), texts.directory / "other")
        other_model = opposite.run(route)
        assert (model == other_model) is spec["equal"]
        return
    if operation == "write":
        if "refused" in spec:
            with pytest.raises(Refused) as error:
                write_model(model)
            texts.check_refusals(error.value, spec["refused"], route)
        else:
            _written_model(model, texts.directory, spec)
        return
    if operation == "select":
        if "refused" in spec:
            with pytest.raises(Refused, match=re.escape(spec["refused"]["say"])) as error:
                select(model, spec["selection"])
            (issue,) = error.value.refusals
            assert issue.rule == spec["refused"]["rule"]
            return
        selected = select(model, spec["selection"])
        _assert_targets(model, selected.kind, selected.rows, spec["addresses"])
        return
    if operation == "links":
        rows = model.links.rows([spec["member"]])
        left = cast(list[str], model.links.column("end_a").decode(rows))
        right = cast(list[str], model.links.column("end_b").decode(rows))
        assert len(rows) == len(spec["ends"])
        assert sorted(tuple(sorted(pair)) for pair in zip(left, right, strict=True)) == sorted(
            tuple(sorted(pair)) for pair in cast(list[list[str]], spec["ends"])
        )
        return
    table = tables[spec.get("table", "domains")]
    if operation == "rows":
        assert list(table.addresses) == spec["addresses"]
        return
    row = _row(model, table, spec["address"], spec.get("ends"))
    if operation == "cell":
        column = table.column(spec["column"])
        if "value" in spec:
            value = column.decode([row])[0]
            assert _typed(value) == _typed(spec["value"]), (value, spec["value"])
        if "state" in spec:
            assert State(column.state[row]).name.lower() == spec["state"]
        if "place" in spec:
            assert int(column.place[row]) >= 0, (spec["column"], spec["place"])
            place = model.place(int(column.place[row]))
            actual = (place.source, place.line, place.column, _key_path(place.key_path))
            assert actual in texts.located(spec["place"], route), actual
    elif operation == "effective":
        effective = table.effective(spec["field"])
        if "known" in spec:
            assert bool(effective.value.state[row] == State.STATED) is spec["known"]
        if "value" in spec:
            value = effective.value.decode([row])[0]
            expected = spec["value"]
            if spec.get("known", True):
                assert effective.value.state[row] == State.STATED
            elif spec["field"] == "ends":
                expected = [Absent() if end is None else end for end in expected]
            assert _typed(value) == _typed(expected), (value, expected)
        if "state" in spec:
            assert State(effective.value.state[row]).name.lower() == spec["state"]
        if "source" in spec:
            origin = int(effective.source[row])
            source = "none"
            if origin >= 0:
                kind = model.kinds[int(effective.source_kind[row])]
                source = tables[kind].address([origin])[0]
            assert source == spec["source"]
        if "places" in spec:
            actual_places: list[_LocatedPath] = []
            for code in effective.places.targets_at(row):
                place = model.place(int(code))
                actual_places.append((place.source, place.line, place.column, _key_path(place.key_path)))
            expected = [texts.located(site, route) for site in spec["places"]]
            assert _same_places(actual_places, expected), (actual_places, expected)
    elif operation == "relation":
        relation = table.relation(spec["name"])
        _assert_targets(
            model, relation.target_kind, relation.targets_at(row), spec["targets"], ordered=ordered
        )
        if "state" in spec:
            assert State(relation.state[row]).name.lower() == spec["state"]
        if "places" in spec:
            code = int(relation.places[row])
            places = () if code < 0 else relation.pool[code]
            actual = [
                (place.source, place.line, place.column, _key_path(place.key_path))
                for item in places
                for place in (model.place(item),)
            ]
            expected = [texts.located(site, route) for site in spec["places"]]
            if ordered:
                assert len(actual) == len(expected) and _same_places(
                    actual, expected, distinct_marks=route != "records"
                ), (actual, expected)
            else:
                assert len(actual) == len(expected) and all(
                    place in options for place, options in zip(actual, expected, strict=True)
                ), (actual, expected)
    else:
        raise AssertionError(f"unknown case operation {operation!r}")


_OBSERVATION_KEYS = {
    "ask": "question results missing_input not_specified refused request",
    "cell": "table address ends column value state place",
    "cost": "rows installed apart physical capex power power_max missing refused",
    "digest": "text value texts equal not_specified",
    "effective": "table address ends field known value state source places",
    "eq": "texts equal",
    "links": "member ends",
    "pairs": "question q not_specified missing_input refused pairs demands",
    "relation": "table address ends name targets state places",
    "rows": "table addresses",
    "select": "selection addresses reports refused",
    "stored": "save_fails alter refused parse broadcast then",
    "write": "refused reread at",
}

_OBSERVATION_ASSERTIONS = {
    "ask": "missing_input not_specified refused request",
    "cell": "value state place",
    "cost": "rows installed apart physical capex power power_max missing refused",
    "effective": "known value state source places",
    "pairs": "not_specified missing_input refused pairs demands",
}


def _expectation_keys(value: object, keys: str, path: str) -> dict[str, Any]:
    assert isinstance(value, dict), f"{path} must be a mapping"
    spec = cast(dict[str, Any], value)
    unknown = spec.keys() - set(keys.split())
    assert not unknown, f"unknown keys in {path}: {', '.join(sorted(map(repr, unknown)))}"
    return spec


def _validate_study_expectations(studies: list[dict[str, Any]], path: str) -> None:
    for study in studies:
        _expectation_keys(study, "name kind cases", path)
        for case in study.get("cases", ()):
            _expectation_keys(case, "nodes links circuits chance occurrences causes trace", f"{path}.cases")


def _validate_nested_observation(operation: str, spec: dict[str, Any]) -> None:
    if "refused" in spec and operation not in {"stored", "select"}:
        for refusal in spec["refused"]:
            _expectation_keys(refusal, "rule at file_at elements say", f"{operation}.refused")
    if "not_specified" in spec:
        keys = "reason at" if operation == "digest" else "reason elements"
        _expectation_keys(spec["not_specified"], keys, f"{operation}.not_specified")
    if operation == "ask" and "request" in spec:
        request = _expectation_keys(spec["request"], "demands studies solver table", "ask.request")
        assert request, "ask.request checks nothing"
        _validate_study_expectations(request.get("studies", []), "ask.request.studies")
        if "table" in request:
            table = _expectation_keys(
                request["table"],
                "name digest producer failed_nodes failed_links keys",
                "ask.request.table",
            )
            assert table, "ask.request.table checks nothing"
    elif operation == "pairs" and "demands" in spec:
        assert spec["demands"], "pairs.demands checks nothing"
    elif operation == "write" and "at" in spec:
        where = _expectation_keys(spec["at"], "path value", "write.at")
        assert where.keys() == {"path", "value"}, "write.at needs a path and a value"
    elif operation == "stored" and "alter" in spec:
        alter = _expectation_keys(
            spec["alter"], "manifest drop add flip reshape object_dtype object", "stored.alter"
        )
        if "object" in alter:
            change = _expectation_keys(alter["object"], "class rename field first", "stored.alter.object")
            assert change.keys() in ({"class", "rename"}, {"class", "field", "first"}), change


def _validate_observations(observations: list[dict[str, Any]]) -> None:
    assert observations, "empty expect"
    for observation in observations:
        assert len(observation) == 1, observation
        ((operation, spec),) = observation.items()
        if operation == "read":
            assert spec == "ok" or (
                isinstance(spec, dict)
                and spec.keys() == {"refused"}
                and isinstance(spec["refused"], list)
                and spec["refused"]
            ), f"invalid read expectation: {spec!r}"
            if isinstance(spec, dict):
                _validate_nested_observation("read", cast(dict[str, Any], spec))
                assert len(observations) == 1, "a refused read has no model to observe"
            continue
        if operation == "reports":
            continue
        assert operation in _OBSERVATION_KEYS, f"unknown case operation {operation!r}"
        spec = _expectation_keys(spec, _OBSERVATION_KEYS[operation], operation)
        if fields := _OBSERVATION_ASSERTIONS.get(operation):
            assert spec.keys() & set(fields.split()), f"{operation} checks nothing"
        _validate_nested_observation(operation, spec)
        if operation == "digest":
            assert spec.keys() in ({"text", "value"}, {"texts", "equal"}, {"not_specified"}), spec
            if "text" in spec:
                assert "sha256:" + sha256(spec["text"].encode()).hexdigest() == spec["value"], spec
        if operation == "reread_add":
            _validate_observations(spec["expect"])
        if operation == "stored" and "then" in spec:
            _validate_observations(spec["then"])


def _routes(texts: _Texts) -> Iterator[tuple[str, Model | Exception]]:
    """Successfully read models are saved and loaded again.

    Refusals at read are checked on the files and the records.
    Damaged archives are the stored cases'.
    """
    files: Model | None = None
    for route in ("files", "records", "stored"):
        try:
            if route == "stored":
                if files is None:
                    continue
                result = texts.reload(files)
            else:
                result = texts.run(route)
        except Exception as error:
            yield route, error
        else:
            if route == "files":
                files = result
            yield route, result


def check_case(case: dict[str, Any], directory: Path, *, ordered: bool = False) -> None:
    _validate_observations(case["expect"])
    reads = [item["read"] for item in case["expect"] if "read" in item]
    assert len(reads) <= 1, reads
    expected = reads[0] if reads else "ok"
    (document,) = cast(list[str], case["docs"])
    libraries = tuple(cast(list[str], case.get("libraries", ())))
    docs = (document, *libraries)
    written = tuple(range(len(docs)))
    failures: list[str] = []
    variants = [(docs, 0)]
    reverse_document, count = _reverse_rules(document)
    if count:
        variants.append(((reverse_document, *libraries), count))
    orders = (written, (0, *reversed(written[1:]))) if len(libraries) > 1 else (written,)
    baseline: Model | None = None
    runs = ((texts, counts, order) for texts, counts in variants for order in orders)
    for run, (inputs, counts, order) in enumerate(runs):
        texts = _Texts(inputs, order, directory / str(run), counts)
        for route, result in _routes(texts):
            label = f"{run + 1}/{route}"
            if isinstance(result, Refused) and isinstance(expected, dict) and route != "stored":
                try:
                    texts.check_refusals(result, cast(list[dict[str, Any]], expected["refused"]), route)
                except (AssertionError, KeyError) as mismatch:
                    failures.append(f"{label} refusals: {mismatch}")
                continue
            if isinstance(result, Exception):
                failures.append(f"{label} read: {type(result).__name__}: {result}")
                continue
            if isinstance(expected, dict):
                failures.append(f"{label} read succeeded; expected {expected}")
                continue
            if baseline is None:
                baseline = result
            elif result != baseline:
                failures.append(f"{label} model differs from the written order")
            for observation in case["expect"]:
                ((operation, spec),) = observation.items()
                if operation != "read":
                    try:
                        _observation(result, operation, spec, texts, route, ordered=ordered)
                    except (Exception, pytest.fail.Exception) as error:
                        failures.append(f"{label} {operation}: {type(error).__name__}: {error}")
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("case", case_parameters("fields"))
def test_field_case(case: dict[str, Any], tmp_path: Path) -> None:
    check_case(case, tmp_path)


@pytest.mark.parametrize("case", case_parameters("composition"))
def test_composition_case(case: dict[str, Any], tmp_path: Path) -> None:
    check_case(case, tmp_path)


@pytest.mark.parametrize("case", case_parameters("physical"))
def test_physical_case(case: dict[str, Any], tmp_path: Path) -> None:
    check_case(case, tmp_path)


@pytest.mark.parametrize("case", case_parameters("domains"))
def test_domain_case(case: dict[str, Any], tmp_path: Path) -> None:
    check_case(case, tmp_path, ordered=True)


@pytest.mark.parametrize("case", case_parameters("demands"))
def test_demand_case(case: dict[str, Any], tmp_path: Path) -> None:
    check_case(case, tmp_path, ordered=True)


@pytest.mark.parametrize("case", case_parameters("tables"))
def test_table_case(case: dict[str, Any], tmp_path: Path) -> None:
    check_case(case, tmp_path, ordered=True)


def test_overdeep_map_leaves_its_sibling_to_be_checked(tmp_path: Path) -> None:
    # The map at level 101 still has a child to skip before reading node b.
    nested = "{k: " * 97 + "x" + "}" * 97
    check_case(
        {
            "id": "cell-an-overdeep-map-leaves-its-sibling-to-be-checked",
            "docs": ["network: {nodes: {a: {attrs: {t: " + nested + "}}, b: {bogus: 1}}}"],
            "expect": [
                {
                    "read": {
                        "refused": [
                            {"rule": "too-deep", "at": ["1:network/nodes/a/attrs/t" + "/k" * 96]},
                            {"rule": "unknown-key", "at": ["1:network/nodes/b/bogus"]},
                        ]
                    }
                }
            ],
        },
        tmp_path,
    )


@pytest.mark.parametrize(
    ("observations", "message"),
    [
        ([], "empty expect"),
        ([{"cell": {"table": "nodes", "address": "n", "column": "attrs.x", "vaule": 1}}], "vaule"),
        ([{"read": "maybe"}], "invalid read expectation"),
        ([{"later": {"read": "ok"}}], "unknown case operation"),
        ([{"digest": {"text": "altered", "value": "sha256:" + "0" * 64}}], "altered"),
    ],
)
def test_invalid_case_observation_is_refused(
    tmp_path: Path, observations: list[dict[str, Any]], message: str
) -> None:
    with pytest.raises(AssertionError, match=message):
        check_case({"docs": ["network: {nodes: {n: {attrs.x: 1}}}"], "expect": observations}, tmp_path)


@pytest.mark.parametrize(
    ("observation", "message"),
    [
        ({"ask": {"question": "q", "request": {"demnads": ["wrong"]}}}, r"ask\.request.*demnads"),
        ({"ask": {"question": "q", "request": {}}}, r"ask\.request checks nothing"),
        (
            {"ask": {"question": "q", "request": {"studies": [{"name": None, "cases": [{"chacne": 1}]}]}}},
            r"ask\.request\.studies\.cases.*chacne",
        ),
        (
            {"effective": {"table": "links", "address": "wire", "field": "capacity"}},
            "effective checks nothing",
        ),
    ],
)
def test_case_observation_requires_a_real_expectation(
    tmp_path: Path, observation: dict[str, Any], message: str
) -> None:
    document = (
        "network: {nodes: {a: {}, b: {}}, links: {wire: {ends: [a, b], capacity: 10}}}\n"
        "domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}\n"
        "demands: {d: {source: a, destination: b, rate: 1}}\n"
        "questions: {q: {type: placement, demands: d}}"
    )
    check_case(
        {
            "docs": [document],
            "expect": [
                {"ask": {"question": "q", "request": {"demands": ["d"]}}},
                {"effective": {"table": "links", "address": "wire", "field": "capacity", "value": 10}},
            ],
        },
        tmp_path / "valid",
    )
    with pytest.raises(AssertionError, match=message):
        check_case({"docs": [document], "expect": [observation]}, tmp_path / "invalid")


def test_refused_case_runs_only_the_files_and_records_routes(tmp_path: Path) -> None:
    texts = _Texts(("unexpected: {}",), (0,), tmp_path)
    runs = list(_routes(texts))
    assert [route for route, _ in runs] == ["files", "records"]
    assert all(isinstance(result, Refused) for _, result in runs)
    assert not (tmp_path / "model.stored").exists()


@pytest.mark.parametrize(
    ("key", "wrong"),
    (
        ("value", 6),
        ("state", "unknown"),
        ("source", "none"),
        ("places", ["1:network/links/l/ends"]),
    ),
)
def test_effective_observation_rejects_each_wrong_key(key: str, wrong: object, tmp_path: Path) -> None:
    texts = _Texts(
        ("network: {nodes: {a: {}, b: {}}, links: {l: {ends: [a, b], metric: 5, capacity: 10}}}",),
        (0,),
        tmp_path,
    )
    model = texts.run("records")
    spec = {
        "table": "links",
        "address": "l",
        "field": "metric",
        "value": 5,
        "source": "l",
        "places": ["1:network/links/l/metric"],
    }
    _observation(model, "effective", spec, texts, "records")
    with pytest.raises(AssertionError):
        _observation(model, "effective", {**spec, key: wrong}, texts, "records")


def test_link_length_is_no_field_to_group_by(tmp_path: Path) -> None:
    texts = _Texts(
        (
            "network: {nodes: {a: {}, b: {}}, links: {l: {ends: [a, b], capacity: 10}}}\n"
            "domains: {d: {expand: {vars: [{v: {links: l, group_by: length}}]}}}",
        ),
        (0,),
        tmp_path,
    )
    for route in ("files", "records"):
        with pytest.raises(Refused, match="links has no field 'length'") as error:
            texts.run(route)
        assert error.value.refusals[0].places[0].key_path == (
            "domains",
            "d",
            "expand",
            "vars",
            Index(0),
            "v",
            "group_by",
        )


def test_unused_blueprint_holding_checks_grammar_without_resolving_ends(tmp_path: Path) -> None:
    source = "blueprints: {B: {links: {c: {ends: [missing, elsewhere]}}, params: {metric: 2}}}"
    texts = _Texts((source,), (0,), tmp_path)
    for route in ("files", "records"):
        assert len(texts.run(route).links) == 0
        invalid = _Texts((source.replace("[missing, elsewhere]", "[missing]"),), (0,), tmp_path)
        with pytest.raises(Refused) as wrong:
            invalid.run(route)
        invalid.check_refusals(wrong.value, [{"rule": "type", "at": ["1:blueprints/B/links/c/ends"]}], route)


def test_unused_blueprint_does_not_check_counting_form_against_width(tmp_path: Path) -> None:
    source = (
        "blueprints: {B: {nodes: {x: {count: 4}}, links: {bad: {ends: ['x[group 1 of size 3]', 'x[4]']}}}}"
    )
    texts = _Texts((source,), (0,), tmp_path)
    used = _Texts((source + "\nnetwork: {nodes: {site: {blueprint: B}}}",), (0,), tmp_path)
    for route in ("files", "records"):
        assert len(texts.run(route).nodes) == 0
        with pytest.raises(Refused) as invalid:
            used.run(route)
        used.check_refusals(
            invalid.value,
            [
                {
                    "rule": "invalid-index",
                    "at": ["1:blueprints/B/links/bad/ends/[0]"],
                }
            ],
            route,
        )


@pytest.mark.parametrize(
    "body",
    (
        "params: {via: {f: 1}}",
        "params: {via.f: 1}",
        "expand: {vars: [{v: {links: '*', group_by: via.length}}]}",
    ),
)
def test_unused_blueprint_fields_check_without_resolving(body: str, tmp_path: Path) -> None:
    texts = _Texts(("{}", f"blueprints: {{B: {{{body}}}}}"), (0, 1), tmp_path)
    for route in ("files", "records"):
        assert len(texts.run(route).links) == 0


def test_definition_parameter_conflict_precedes_held_record_validation(tmp_path: Path) -> None:
    texts = _Texts(
        ("blueprints: {B: {links: {c: {}}, params: {metric: 3}, params.metric: 4}}",),
        (0,),
        tmp_path,
    )
    for route in ("files", "records"):
        with pytest.raises(Refused) as wrong:
            texts.run(route)
        texts.check_refusals(
            wrong.value,
            [
                {
                    "rule": "stated-twice",
                    "at": ["1:blueprints/B/params/metric", "1:blueprints/B/params/metric"],
                }
            ],
            route,
        )
