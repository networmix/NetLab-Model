"""Check a time study's load series at attachment, at projection and in an answers document."""

import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from _netgraph import netgraph_replay
from test_time_attach import e1_model, e1_rows
from test_timed_capture import two_demand_capture

import netlab_model as n
from netlab_model._answers_schema import Invalid, check_fullest_loads

VERSIONS = {"netlab-sim": "sim"}
SCOPE = ("domain", "net")
END, INSTALL = Fraction(1, 10), Fraction(1, 20)
Study = n.TimeStudy
Loads = tuple[n.LoadSeries, ...]


def level(value: Any, capacity: Any = 11) -> tuple[n.LoadInterval, ...]:
    return (n.LoadInterval(0, END, value, capacity),)


def rerouted(before: Any, after: Any) -> tuple[n.LoadInterval, ...]:
    return (n.LoadInterval(0, INSTALL, before, 11), n.LoadInterval(INSTALL, END, after, 11))


def series(*directions: tuple[n.LoadInterval, ...], loops: Any = ()) -> Loads:
    return (n.LoadSeries(SCOPE, directions, loops),)


# Demand A to D of 10 splits evenly until router A installs its route around the failed B-D.
CONTROL = series(level(5), level(0))
CUT = series(rerouted(5, 10), level(0))


def supplied(
    *, loads: tuple[Loads | None, Loads | None] = (CONTROL, CUT), **changes: Any
) -> tuple[n.Model, n.Request, Study]:
    model = e1_model()
    request = n.ask(model, "loss")
    runs = tuple(replace(run, loads=part) for run, part in zip(e1_rows(request), loads, strict=True))
    fields: dict[str, Any] = {"scopes": request.network.bind_loads(("A-C",)), **changes}
    return model, request, n.TimeStudy(runs, **fields)


def attached(
    model: n.Model, request: n.Request, study: Study, q: Fraction = Fraction(1)
) -> n.Answer[n.TimeStudy]:
    return n.attach(model, request, n.Result(request.token, q, (study,)))


def reference() -> dict[str, Any]:
    model, request, study = supplied()
    return n.project_answers(model, [attached(model, request, study)], versions=VERSIONS)


def test_the_reference_case_is_written_and_read(tmp_path: Path) -> None:
    # Both sides of A-B, A-C, B-D and C-D, in this order.
    idle = level(0)
    control = series(*(side for _ in range(4) for side in (level(5), idle)), loops=())
    cut = series(
        *(rerouted(5, 0), idle),
        *(rerouted(5, 10), idle),
        *(level(0, 0), level(0, 0)),
        *(rerouted(5, 10), idle),
        loops=((0, Fraction(1, 40)), (INSTALL, END)),
    )
    model, request, study = supplied(loads=(control, cut))
    scopes = request.network.bind_loads(True)
    answer = attached(model, request, replace(study, scopes=scopes))
    assert answer.studies[0].scopes == scopes
    assert [run.loads for run in answer.studies[0].runs] == [control, cut]

    document = n.project_answers(model, [answer], versions=VERSIONS)
    (written,) = document["answers"][0]["result"]["studies"]
    scope = {"kind": "domain", "address": "net"}
    assert written["load_basis"] == "traffic"
    assert written["scopes"] == [
        {
            "scope": scope,
            "directions": [
                {"link": "A-B", "from": "A", "to": "B"},
                {"link": "A-B", "from": "B", "to": "A"},
                {"link": "A-C", "from": "A", "to": "C"},
                {"link": "A-C", "from": "C", "to": "A"},
                {"link": "B-D", "from": "B", "to": "D"},
                {"link": "B-D", "from": "D", "to": "B"},
                {"link": "C-D", "from": "C", "to": "D"},
                {"link": "C-D", "from": "D", "to": "C"},
            ],
        }
    ]
    unused = {"intervals": [[0, "1/10", 0, 11]]}
    failed = {"intervals": [[0, "1/10", 0, 0]]}
    detour = {"intervals": [[0, "1/20", 5, 11], ["1/20", "1/10", 10, 11]]}
    assert written["runs"][0]["loads"] == [
        {
            "scope": scope,
            "directions": [{"intervals": [[0, "1/10", 5, 11]]}, unused] * 4,
            "loop_intervals": [],
            "loss": None,
        }
    ]
    assert written["runs"][1]["loads"] == [
        {
            "scope": scope,
            "directions": [
                {"intervals": [[0, "1/20", 5, 11], ["1/20", "1/10", 0, 11]]},
                unused,
                detour,
                unused,
                failed,
                failed,
                detour,
                unused,
            ],
            "loop_intervals": [[0, "1/40"], ["1/20", "1/10"]],
            "loss": None,
        }
    ]
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path) == document


def test_amounts_are_multiples_of_a_fractional_quantum() -> None:
    model, request, study = supplied(loads=(series(level(Fraction(9, 2)), level(0)), CUT))
    answer = attached(model, request, study, Fraction(1, 2))
    document = n.project_answers(model, [answer], versions=VERSIONS)
    (written,) = document["answers"][0]["result"]["studies"]
    assert written["runs"][0]["loads"][0]["directions"][0] == {"intervals": [[0, "1/10", "9/2", 11]]}
    with pytest.raises(ValueError, match=r"runs/0/loads/0/directions/0/intervals/0: .*multiples"):
        attached(model, request, study)


def test_empty_coverage_keeps_the_roster_and_no_interval() -> None:
    model, request, study = supplied(loads=(series((), ()), series((), ())))
    stopped = tuple(
        replace(
            run,
            run={**run.run, "status": "incomplete_baseline", "covered": (0, 0)},
            convergence={"reason": "incomplete_baseline"},
            loss=(),
            downtime=(),
            events=(),
            peak=None,
            delivery=None,
        )
        for run in study.runs
    )
    answer = attached(model, request, replace(study, runs=stopped))
    document = n.project_answers(model, [answer], versions=VERSIONS)
    (written,) = document["answers"][0]["result"]["studies"]
    assert len(written["scopes"][0]["directions"]) == 2
    assert [run["loads"][0]["directions"] for run in written["runs"]] == [[{"intervals": []}] * 2] * 2
    loaded = tuple(replace(run, loads=CONTROL) for run in stopped)
    with pytest.raises(ValueError, match=r"directions/0/intervals: load intervals must cover the run"):
        attached(model, request, replace(study, runs=loaded))


def test_a_document_can_hold_answers_with_and_without_series() -> None:
    authored: Any = n.model_document(e1_model())
    authored["questions"]["again"] = authored["questions"]["loss"]
    model = n.build_model(authored)
    first, second = n.ask(model, "loss"), n.ask(model, "again")
    runs = tuple(replace(run, loads=part) for run, part in zip(e1_rows(first), (CONTROL, CUT), strict=True))
    loaded = attached(model, first, n.TimeStudy(runs, scopes=first.network.bind_loads(("A-C",))))
    plain = attached(model, second, n.TimeStudy(e1_rows(second)))
    mixed = n.project_answers(model, [plain, loaded], versions=VERSIONS)
    assert n.build_answers(mixed) == mixed
    alone = n.project_answers(model, [plain], versions=VERSIONS)
    assert mixed["answers"][0] == alone["answers"][0]
    (study,) = alone["answers"][0]["result"]["studies"]
    assert not {"load_basis", "scopes"} & study.keys()
    assert not any("loads" in run for run in study["runs"])


def test_every_study_of_a_question_has_series_or_none_has() -> None:
    document = reference()
    studies = document["answers"][0]["result"]["studies"]
    other = deepcopy(studies[0])
    for run in other["runs"]:
        run["context"]["study"] = "other"
    studies.append(other)
    assert n.build_answers(document) == document
    del other["load_basis"], other["scopes"]
    for run in other["runs"]:
        del run["loads"]
    with pytest.raises(ValueError, match=r"studies/1/scopes: all studies of a question"):
        n.build_answers(document)


Edit = Callable[[dict[str, Any], dict[str, Any]], object]


def intervals(*rows: list[Any]) -> Edit:
    """Replace the cut run's intervals from A to C."""
    return lambda _study, loads: loads["directions"][0].update(intervals=list(rows))


def loops(*periods: list[Any]) -> Edit:
    return lambda _study, loads: loads.update(loop_intervals=list(periods))


def both_scopes(study: dict[str, Any], _loads: dict[str, Any]) -> None:
    for part in (study, *study["runs"]):
        part["scopes" if part is study else "loads"][0]["scope"]["kind"] = "mesh"


BROKEN: list[tuple[Edit, str]] = [
    (lambda s, _: [s.pop("scopes"), s.pop("load_basis")], r"runs/0/loads: a run has load series exactly"),
    (lambda s, _: s["runs"][1].pop("loads"), r"runs/1/loads: a run has load series exactly"),
    (lambda s, _: s.pop("load_basis"), r"load_basis: required"),
    (lambda s, _: s.pop("scopes"), r"scopes: required"),
    (lambda s, _: s.update(load_basis="wire"), r"load_basis: expected 'traffic'"),
    (lambda s, _: s["runs"][1]["run"].update(rate_unit="Mb/s"), r"runs/1/run/rate_unit"),
    (lambda s, _: s["runs"][1]["run"].update(time_unit="ms"), r"runs/1/run/time_unit"),
    (both_scopes, r"/scope/kind: expected 'domain'"),
    (lambda _, r: r["scope"].update(address="other"), r"runs/1/loads/0/scope: load scope differs"),
    (lambda s, _: s["scopes"].append(s["scopes"][0]), r"scopes: wrong array length"),
    (lambda s, _: s.update(scopes=[]), r"scopes: wrong array length"),
    (lambda s, _: s["runs"][1].update(loads=[]), r"runs/1/loads: wrong array length"),
    (lambda s, _: s["runs"][1]["loads"].append(s["runs"][1]["loads"][0]), r"runs/1/loads: wrong array"),
    (
        lambda s, _: s["scopes"][0]["directions"].__setitem__(1, s["scopes"][0]["directions"][0]),
        r"scopes/0/directions/1: duplicate",
    ),
    (lambda s, _: s["scopes"][0]["directions"].reverse(), r"scopes/0/directions/1: .*address order"),
    (lambda _, r: r["directions"].pop(), r"loads/0/directions: loads need one entry"),
    (
        lambda _, r: r["directions"].append(r["directions"][1]),
        r"loads/0/directions: loads need one entry",
    ),
    (intervals(), r"directions/0/intervals: .*cover the run"),
    (intervals([0, "1/20", 5, 11]), r"directions/0/intervals: .*cover the run"),
    (intervals([0, "1/5", 5, 11]), r"directions/0/intervals: .*cover the run"),
    (intervals(["1/20", "1/10", 5, 11]), r"intervals/0: .*without a gap"),
    (intervals([0, "1/40", 5, 11], ["1/20", "1/10", 10, 11]), r"intervals/1: .*without a gap"),
    (intervals([0, "1/20", 5, 11], ["1/40", "1/10", 10, 11]), r"intervals/1: .*without a gap"),
    (intervals([0, 0, 0, 11], [0, "1/10", 5, 11]), r"intervals/0: .*positive length"),
    (intervals([0, "1/20", 5, 11], ["1/20", "1/10", 5, 11]), r"intervals/1: .*merged"),
    (intervals([0, "1/10", 12, 11]), r"intervals/0: .*exceed its capacity"),
    (intervals([0, "1/10", -1, 11]), r"intervals/0/2: expected at least 0"),
    (intervals([0, "1/10", "9/2", 11]), r"intervals/0: .*multiples"),
    (intervals([0, "1/10", 5, "21/2"]), r"intervals/0: .*multiples"),
    (intervals([0, "1/10", 5.0, 11]), r"intervals/0/2: .*floating-point"),
    (intervals([0, "2/20", 5, 11]), r"intervals/0/1: .*reduced fraction"),
    (intervals([0, "1/10", 5]), r"intervals/0: wrong array length"),
    (intervals([0, "1/10", 5, 11, 0]), r"intervals/0: wrong array length"),
    (loops(["1/20", "1/10"], [0, "1/40"]), r"loop_intervals/1: .*ordered"),
    (loops([0, 0]), r"loop_intervals/0: .*nonempty"),
    (loops([0, "1/20"], ["1/20", "1/10"]), r"loop_intervals/1: .*merged"),
    (loops([0, "1/5"]), r"loop_intervals/0: .*inside"),
    (loops(["-1/20", "1/20"]), r"loop_intervals/0: .*inside"),
]


@pytest.mark.parametrize(("edit", "where"), BROKEN)
def test_a_document_with_a_wrong_series_is_refused(edit: Edit, where: str) -> None:
    document = reference()
    assert n.build_answers(document) == document
    (study,) = document["answers"][0]["result"]["studies"]
    edit(study, study["runs"][1]["loads"][0])
    with pytest.raises(ValueError, match=where):
        n.build_answers(document)


def filled() -> dict[str, Any]:
    """The reference document with the fullest directions of its cut."""
    document = reference()
    (study,) = document["answers"][0]["result"]["studies"]
    part = {"link": "A-B", "from": "A", "to": "B"}
    detour = {"link": "A-C", "from": "A", "to": "C"}
    study["runs"][1]["peak"]["start"] = "1/20"
    study["runs"][1]["fullest"] = [
        {"interval": [0, "1/20"], "direction": part, "load": 5, "capacity": 11, "ties": 2},
        {"interval": ["1/20", "1/10"], "direction": detour, "load": 10, "capacity": 11, "ties": 1},
    ]
    return document


def test_the_fullest_directions_agree_with_the_load_series() -> None:
    document = filled()
    assert n.build_answers(document) == document
    (study,) = document["answers"][0]["result"]["studies"]
    # The series of A-C tell of a fuller direction, of another load of it and of a tie that nobody counted.
    study["runs"][1]["loads"][0]["directions"][0]["intervals"] = [
        [0, "1/20", 6, 11],
        ["1/20", "1/10", 10, 11],
    ]
    with pytest.raises(ValueError, match="fullest/0: the load series have a fuller direction"):
        n.build_answers(document)
    study["runs"][1]["loads"][0]["directions"][0]["intervals"] = [[0, "1/20", 5, 11], ["1/20", "1/10", 9, 11]]
    with pytest.raises(ValueError, match="fullest/1: the load series give this direction another load"):
        n.build_answers(document)
    document = filled()
    (study,) = document["answers"][0]["result"]["studies"]
    study["runs"][1]["fullest"][0]["ties"] = 0
    with pytest.raises(ValueError, match="fullest/0/ties: the load series have more directions"):
        n.build_answers(document)
    study["runs"][1]["fullest"][0] = {"interval": [0, "1/20"]}
    with pytest.raises(ValueError, match="fullest/0: an interval with capacity needs its fullest direction"):
        n.build_answers(document)


@pytest.mark.parametrize(("start", "refused"), [(50, False), (49, True)])
def test_directions_that_take_turns_are_one_tie(start: int, refused: bool) -> None:
    """One other direction at a time is as full as A-B, whose row goes on while they change."""
    names = [{"link": f"{a}-{b}", "from": a, "to": b} for a, b in ("AB", "CD", "EF")]
    rows = [{"interval": [0, 100], "direction": names[0], "load": 6, "capacity": 10, "ties": 1}]
    loads = [
        [[0, 100, 6, 10]],
        [[0, 50, 6, 10], [50, 100, 0, 10]],
        [[0, start, 0, 10], [start, 100, 6, 10]],
    ]
    series = {"directions": [{"intervals": one} for one in loads]}
    if refused:
        with pytest.raises(Invalid, match="more directions with this share"):
            check_fullest_loads(rows, series, {"directions": names}, ())
    else:
        check_fullest_loads(rows, series, {"directions": names}, ())


@pytest.mark.parametrize("load", [6, 0])
@pytest.mark.parametrize(
    ("ties", "whole", "message"), [(2, True, None), (1, False, "more"), (3, True, "fewer")]
)
def test_equal_directions_are_counted_by_capacity(
    load: int, ties: int, whole: bool, message: str | None
) -> None:
    """Without traffic every direction with capacity is as full, and one without any never is."""
    names = [{"link": f"{a}-{b}", "from": a, "to": b} for a, b in ("AB", "CD", "EF", "GH")]
    rows = [{"interval": [0, 100], "direction": names[0], "load": load, "capacity": 10, "ties": ties}]
    series = {"directions": [{"intervals": [[0, 100, load, 10]]} for _ in names[:3]]}
    series["directions"].append({"intervals": [[0, 100, 0, 0]]})
    if message is None:
        check_fullest_loads(rows, series, {"directions": names}, (), whole=whole)
        return
    with pytest.raises(Invalid, match=f"{message} directions with this share"):
        check_fullest_loads(rows, series, {"directions": names}, (), whole=whole)
    if ties == 3:
        # A selection of links can leave out the third one.
        check_fullest_loads(rows, series, {"directions": names}, ())


def test_the_first_of_the_equal_directions_stands_for_them() -> None:
    names = [{"link": f"{a}-{b}", "from": a, "to": b} for a, b in ("AB", "CD")]
    rows = [{"interval": [0, 100], "direction": names[1], "load": 6, "capacity": 10, "ties": 1}]
    series = {"directions": [{"intervals": [[0, 100, 6, 10]]} for _ in names]}
    with pytest.raises(Invalid, match="stands for all"):
        check_fullest_loads(rows, series, {"directions": names}, ())
    # It is refuted also if the loads leave out the direction that the row names.
    with pytest.raises(Invalid, match="stands for all"):
        check_fullest_loads(rows, {"directions": series["directions"][:1]}, {"directions": names[:1]}, ())
    # A later one that is as full does not refute it.
    rows[0]["direction"] = names[0]
    check_fullest_loads(rows, {"directions": series["directions"][1:]}, {"directions": names[1:]}, ())


PLAIN_ROWS: Any = ((0, END, 5, 11),)
LISTED_ROWS: Any = [*level(5)]


@pytest.mark.parametrize(
    ("loads", "where"),
    [
        (series(level("5"), level(0)), "direction 0: expected integers or Fraction values, got '5'"),
        (series(level("9/2"), level(0)), "direction 0: expected integers or Fraction values, got '9/2'"),
        (series(level(5), level(0, 11.0)), "direction 1: expected integers"),
        (series(level(True), level(0)), "direction 0: expected integers"),
        (series(level(np.int64(5)), level(0)), "direction 0: expected integers"),
        (series(level(5), level(0), loops=((0, "1/20"),)), "loop intervals: expected integers"),
        (series(level(5), level(0), loops=([0, INSTALL],)), "loop intervals: write each as a"),
        (series(PLAIN_ROWS, level(0)), "direction 0: write each interval as a LoadInterval"),
        (series(LISTED_ROWS, level(0)), "direction 0: write its intervals as a tuple"),
        ([*CONTROL], "as a LoadSeries of tuples"),
        (({"scope": SCOPE},), "as a LoadSeries of tuples"),
    ],
)
def test_live_series_hold_typed_rows_of_exact_numbers(loads: Any, where: str) -> None:
    model, request, study = supplied()
    answer = attached(model, request, study)
    control, cut = answer.studies[0].runs
    changed = (replace(control, loads=loads), cut)
    with pytest.raises(ValueError, match=f"runs/0/loads: .*{where}"):
        attached(model, request, replace(study, runs=changed))
    with pytest.raises(ValueError, match=f"runs/0/loads: .*{where}"):
        n.project_answers(
            model, [replace(answer, studies=(replace(answer.studies[0], runs=changed),))], versions=VERSIONS
        )


def direction(link: str, a: str, b: str) -> n.LoadDirection:
    return n.LoadDirection(link, a, b)


@pytest.mark.parametrize(
    ("directions", "where"),
    [
        ((direction("A-C", "C", "A"), direction("A-C", "A", "C")), "the roster differs"),
        ((direction("A-C", "A", "C"), direction("A-C", "A", "C")), "the roster differs"),
        ((direction("A-C", "A", "C"),), "the roster differs"),
        ((direction("A-C", "A", "D"), direction("A-C", "D", "A")), "the roster differs"),
        ((), "the roster differs"),
        ((direction("A-X", "A", "C"), direction("A-X", "C", "A")), "no wire has the link address 'A-X'"),
        ((("A-C", "A", "C"), ("A-C", "C", "A")), "write each scope as the LoadRoster"),
    ],
)
def test_a_roster_is_the_one_its_links_have_on_the_model(directions: Any, where: str) -> None:
    model, request, study = supplied()
    answer = attached(model, request, study)
    scopes = (n.LoadRoster(SCOPE, directions),)
    with pytest.raises(ValueError, match=where):
        attached(model, request, replace(study, scopes=scopes))
    with pytest.raises(ValueError, match=where):
        n.project_answers(
            model, [replace(answer, studies=(replace(answer.studies[0], scopes=scopes),))], versions=VERSIONS
        )


def test_a_roster_takes_its_wires_from_the_model_when_the_network_is_replaced() -> None:
    model, request, study = supplied()
    # The links are A-B, A-C, B-D and C-D, so this network has A-C lead to B.
    network = replace(request.network, b=request.network.b[[1, 0, 2, 3]])
    assert network.bind_loads(("A-C",)) == study.scopes
    changed = replace(request, network=network)
    answer = attached(model, changed, study)
    assert answer.studies[0].scopes == study.scopes
    forged = (n.LoadRoster(SCOPE, (direction("A-C", "A", "B"), direction("A-C", "B", "A"))),)
    with pytest.raises(ValueError, match="the roster differs"):
        attached(model, changed, replace(study, scopes=forged))
    with pytest.raises(ValueError, match="the roster differs"):
        n.project_answers(
            model, [replace(answer, studies=(replace(answer.studies[0], scopes=forged),))], versions=VERSIONS
        )

    # H holds the wire H/x and carries no traffic itself. This network lists the row of H as a wire.
    authored: Any = n.model_document(model)
    authored["network"]["links"]["H"] = {"ends": ["B", "C"], "links": {"x": {"capacity": 11}}}
    model = n.build_model(authored)
    request = n.ask(model, "loss")
    assert request.network.link_rows.tolist() == [0, 1, 2, 3, 5]
    rows = request.network.link_rows.copy()
    rows[-1] = 4
    network = replace(request.network, link_rows=rows)
    assert network.bind_loads(True) == request.network.bind_loads(True)
    with pytest.raises(n.Refused, match="no wire has the link address 'H'"):
        network.bind_loads(("H",))
    changed = replace(request, network=network)
    runs = tuple(replace(run, loads=part) for run, part in zip(e1_rows(request), (CONTROL, CUT), strict=True))
    study = n.TimeStudy(runs, scopes=request.network.bind_loads(("H/x",)))
    answer = attached(model, changed, study)
    forged = (n.LoadRoster(SCOPE, (direction("H", "B", "C"), direction("H", "C", "B"))),)
    with pytest.raises(ValueError, match="no wire has the link address 'H'"):
        attached(model, changed, replace(study, scopes=forged))
    with pytest.raises(ValueError, match="no wire has the link address 'H'"):
        n.project_answers(
            model, [replace(answer, studies=(replace(answer.studies[0], scopes=forged),))], versions=VERSIONS
        )


def test_a_roster_of_another_models_network_is_refused() -> None:
    model, request, study = supplied()
    answer = attached(model, request, study)
    authored: Any = n.model_document(model)
    authored["network"]["links"]["foreign"] = authored["network"]["links"].pop("A-C")
    network = n.resolved_network(n.build_model(authored))
    changed = replace(request, network=network)
    foreign = replace(study, scopes=network.bind_loads(("foreign",)))
    refusal = "question 'loss': the network comes from another model"
    with pytest.raises(ValueError, match=refusal):
        attached(model, changed, foreign)
    with pytest.raises(ValueError, match=refusal):
        n.project_answers(
            model,
            [replace(answer, request=changed, studies=(replace(answer.studies[0], scopes=foreign.scopes),))],
            versions=VERSIONS,
        )


def test_a_roster_names_the_models_routing_domain_once() -> None:
    model, request, study = supplied()
    assert study.scopes is not None
    (roster,) = study.scopes
    renamed = replace(roster, scope=("domain", "other"))
    for scopes in ((renamed,), (roster, roster), ()):
        with pytest.raises(ValueError, match="the roster differs"):
            attached(model, request, replace(study, scopes=scopes))


def test_attach_needs_the_scopes_and_every_runs_series_together() -> None:
    parts: list[tuple[tuple[Loads | None, Loads | None], dict[str, Any]]] = [
        ((CONTROL, None), {}),
        ((None, None), {}),
        ((CONTROL, CUT), {"scopes": None}),
    ]
    for loads, changes in parts:
        with pytest.raises(ValueError, match="a run has load series exactly when its study"):
            attached(*supplied(loads=loads, **changes))


def test_a_results_document_does_not_take_a_series() -> None:
    _, _, study = supplied()
    row: dict[str, Any] = dict(study.runs[0].record())
    assert n.build_results({"time_runs": [row]}).time_runs[0].loads is None
    with pytest.raises(n.Refused, match="undeclared field 'time_runs.loads'"):
        row["loads"] = ()
        n.build_results({"time_runs": [row]})


def test_measured_zero_is_distinct_from_a_loss_that_was_not_recorded(tmp_path: Path) -> None:
    model, request, study = supplied(loads=((replace(CONTROL[0], loss=()),), CUT))
    doc = n.project_answers(model, [attached(model, request, study)], versions=VERSIONS)
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert n.read_answers(path) == doc
    first, second = (run["loads"][0] for run in doc["answers"][0]["result"]["studies"][0]["runs"])
    assert first["loss"] == [] and second["loss"] is None
    del second["loss"]
    with pytest.raises(ValueError, match=r"runs/1/loads/0/loss: required field is missing"):
        n.build_answers(doc)


def loss_document() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    model, request, study = supplied()
    bulk = n.LoadLoss("capacity", 1, (n.LossInterval(INSTALL, END, 3),), out=0)
    first = n.LoadLoss("no_route", 0, (n.LossInterval(0, END, 2),), in_=0)
    second = n.LoadLoss("no_route", 1, (n.LossInterval(INSTALL, END, 3),), in_=0)
    own = n.LoadLoss("no_route", -1, (n.LossInterval(0, END, 2),), at="D")
    cut = replace(CUT[0], directions=(rerouted(5, 11), level(0)), loss=(bulk, first, second, own))
    runs = (
        replace(study.runs[0], loads=(replace(CONTROL[0], loss=()),)),
        replace(study.runs[1], loads=(cut,)),
    )
    doc = n.project_answers(model, [attached(model, request, replace(study, runs=runs))], versions=VERSIONS)
    rows = doc["answers"][0]["result"]["studies"][0]["runs"][1]["loads"][0]["loss"]
    return doc, rows


def test_loss_projection_names_the_input_and_preserves_exact_intervals(tmp_path: Path) -> None:
    doc, rows = loss_document()
    assert rows == [
        {"out": 0, "cause": "capacity", "priority": 1, "intervals": [["1/20", "1/10", 3]]},
        {"in": 0, "cause": "no_route", "priority": 0, "intervals": [[0, "1/10", 2]]},
        {"in": 0, "cause": "no_route", "priority": 1, "intervals": [["1/20", "1/10", 3]]},
        {"at": "D", "cause": "no_route", "priority": -1, "intervals": [[0, "1/10", 2]]},
    ]
    path = tmp_path / "losses.json"
    path.write_text(json.dumps(doc), encoding="utf8")
    assert n.read_answers(path) == doc


@pytest.mark.parametrize(
    ("index", "changes", "where"),
    [
        (0, {"out": 2}, r"0/out: .*no direction"),
        (0, {"in": 0}, r"0: .*exactly one"),
        (0, {"cause": "typo"}, r"0/cause: expected one of"),
        (0, {"cause": "no_route"}, r"0/out: .*cannot occur"),
        (0, {"priority": False}, r"0/priority: expected integer"),
        (0, {"intervals": [[0, "1/10", 3]]}, r"0/intervals: .*requires full"),
        (0, {"intervals": [["1/20", "1/5", 3]]}, r"0/intervals/0: .*coverage"),
        (0, {"intervals": [["1/20", "1/10", 0]]}, r"0/intervals/0/2"),
        (1, {"intervals": [[0, "1/20", 2], ["1/20", "1/10", 2]]}, r"1/intervals/1: .*merged"),
        (1, {"intervals": [[0, "1/10", 2], ["1/20", "1/10", 3]]}, r"1/intervals/1: .*ordered"),
        (1, {"intervals": [[0, "1/10", "1/2"]]}, r"1/intervals/0/2: .*quantum"),
        (2, {"intervals": [[0, "1/10", 4]]}, r"1/intervals: input loss exceeds"),
        (2, {"priority": 0}, r"2: loss rows must be unique"),
    ],
)
def test_wrong_loss_row_is_refused_at_its_place(index: int, changes: dict[str, Any], where: str) -> None:
    doc, rows = loss_document()
    rows[index].update(changes)
    with pytest.raises(ValueError, match=rf"loads/0/loss/{where}"):
        n.build_answers(doc)


@pytest.mark.parametrize("marks", [[], [[0, "1/40"]], [["1/40", "1/10"]]])
def test_loop_loss_must_fit_inside_a_mark(marks: list[list[int | str]]) -> None:
    doc, rows = loss_document()
    rows[1]["cause"] = "loop"
    series = doc["answers"][0]["result"]["studies"][0]["runs"][1]["loads"][0]
    series["loop_intervals"] = marks
    with pytest.raises(ValueError, match=r"loss/1/intervals/0: loop loss must be inside a loop interval"):
        n.build_answers(doc)
    series["loop_intervals"] = [[0, "1/10"]]
    n.build_answers(doc)


@pytest.mark.parametrize("cause", ["down", "drop"])
def test_blocked_direction_cannot_carry_on_any_part_of_a_loss_interval(cause: str) -> None:
    doc, rows = loss_document()
    series = doc["answers"][0]["result"]["studies"][0]["runs"][1]["loads"][0]
    series["directions"][1]["intervals"] = [[0, "1/20", 0, 11], ["1/20", "1/10", 1, 11]]
    rows.insert(1, {"out": 1, "cause": cause, "priority": 0, "intervals": [[0, "1/10", 2]]})
    with pytest.raises(ValueError, match=r"loss/1/intervals: down or drop loss requires zero load"):
        n.build_answers(doc)
    rows[1]["intervals"] = [[0, "1/20", 2]]
    n.build_answers(doc)


@pytest.mark.parametrize("loss", [None, ()], ids=["not recorded", "zero"])
def test_unrecorded_loss_stays_unrecorded_beside_a_static_answer(
    loss: tuple[()] | None, tmp_path: Path
) -> None:
    timed, row, capture = two_demand_capture(8)
    row["run"]["requested_tables"] = [0]
    row["tables_at"] = [{"instant": 0, "table": "cap"}]
    part = n.LoadSeries(SCOPE, ((n.LoadInterval(0, 1, 8, 8),), (n.LoadInterval(0, 1, 0, 8),)), loss=loss)
    study = n.TimeStudy(
        (n.TimeRunResult(**row, loads=(part,)),),
        scopes=timed.network.bind_loads(("ab",)),
        records={"cap": capture},
    )
    loaded = attached(timed.model, timed, study)
    request = n.ask(timed.model, "replay", results=n.build_results({"results": {"cap": capture}}))
    replayed = n.attach(timed.model, request, netgraph_replay(request))
    versions = {**VERSIONS, "ngraph": "ngraph", "netgraph-core": "core"}
    for order in ([loaded, replayed], [replayed, loaded]):
        document = n.project_answers(timed.model, order, versions=versions)
        path = tmp_path / "answers.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        assert n.read_answers(path) == document
        results = {answer["question"]: answer["result"]["studies"][0] for answer in document["answers"]}
        assert results["replay"]["cases"][0]["cause_weights"] == [{"causes": [], "weight": "1/1"}]
        (saved,) = results["q"]["runs"][0]["loads"]
        assert saved["loss"] == (None if loss is None else [])
        del saved["loss"]
        with pytest.raises(ValueError, match=r"runs/0/loads/0/loss: required field is missing"):
            n.build_answers(document)
