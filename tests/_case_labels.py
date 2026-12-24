"""Read the causes and the first traces of cases by their names."""

from netlab_model import Cases, Model, cause_labels

Labels = tuple[tuple[str, str], ...]


def case_labels(model: Model, cases: Cases) -> tuple[Labels, ...]:
    return tuple(cause_labels(model, causes) for causes in cases.causes)


def trace_labels(model: Model, cases: Cases) -> tuple[tuple[int, int, Labels] | None, ...]:
    assert cases.traces is not None
    return tuple(
        None if trace is None else (trace[0], trace[1], cause_labels(model, trace[2]))
        for trace in cases.traces
    )
