"""Diagnostics for links between the ends of cut carriers."""

from pathlib import Path

import pytest

from netlab_model import UnroutedLinkWarning, load_model, read_model, save_model

NETWORK = """units: {rate: Gb/s, time: s, length: km}
physical:
  city:
    physical:
      east: {physical: {one: {}, two: {}}}
      west: {}
      north: {}
  first: {ends: [city/north, city/east]}
  second: {ends: [city/north, city/west]}
  duct: {segments: [first, second]}
network:
  nodes:
    a: {location: city/east/one}
    b: {location: city/west}
    c: {location: city/east/two}
  links:
    main: {ends: [a, b], capacity: 10, via: duct}
    spare: {ends: [b, a], capacity: 10}
    local: {ends: [a, c], capacity: 10}
"""


WEIGHTED = "{domains: [road, other], any: 1, weight_by: attrs.risk}"
UNLIKELY = (
    "domains: {road: {physical: duct, failure: {}, attrs: {risk: %d}}, "
    "other: {links: local, failure: {}, attrs: {risk: %d}}}\n"
    f"failures: {{cut: {WEIGHTED}}}\n"
)
POLICY = UNLIKELY.replace(WEIGHTED, f"{{modes: [{{weight: 1, failures: [{WEIGHTED}]}}]}}")
REPAIRED = (
    "rules: [{physical: first, set: {length: 1, time_to_repair: {mean: 1}, "
    "time_to_failure: {rate: {events: %d, length: 1, duration: 1}}}}]\n"
    "failures: {cut: {physical: first, probability: steady_state}}\n"
)


@pytest.mark.parametrize(
    "cut",
    (
        "failures: {cut: {physical: duct}}",
        "failures: {cut: {physical: first}}",
        "domains: {risk: {physical: duct, failure: {}}}\nfailures: {cut: {domains: risk}}",
        "domains: {risk: {domains: {trench: {physical: duct}}, failure: {}}}\n"
        "failures: {cut: {modes: [{weight: 1, failures: [{domains: risk}]}]}}",
        UNLIKELY % (1, 1),
        POLICY % (1, 1),
        REPAIRED % 1,
    ),
)
def test_model_warns_where_a_link_could_use_the_cut_carrier(tmp_path: Path, cut: str) -> None:
    path = tmp_path / "network.yaml"
    path.write_text(NETWORK + cut + "\n")
    model = read_model(path)
    (warning,) = model.warnings
    assert isinstance(warning, UnroutedLinkWarning)
    assert (warning.code, warning.record, warning.count) == ("unrouted-inter-site-link", "spare", 1)
    assert warning.place.source == str(path)
    assert "write it in via" in warning.message
    stored = tmp_path / "network.model"
    save_model(model, stored)
    assert load_model(stored).warnings == (warning,)


def test_model_groups_parallel_links_into_one_warning(tmp_path: Path) -> None:
    path = tmp_path / "network.yaml"
    links = "".join(f"    w{i}: {{ends: [a, b], capacity: 10}}\n" for i in range(5))
    path.write_text(NETWORK + links + "failures: {cut: {physical: duct}}\n")
    (warning,) = read_model(path).warnings
    assert isinstance(warning, UnroutedLinkWarning)
    assert (warning.count, warning.examples) == (6, ("spare", "w0", "w1"))


@pytest.mark.parametrize(
    "failure",
    (
        "",
        "failures: {cut: {physical: city/west}}\n",
        "domains: {risk: {links: main, failure: {}}}\nfailures: {cut: {domains: risk}}\n",
        UNLIKELY % (0, 1),
        POLICY % (0, 1),
        REPAIRED % 0,
    ),
)
def test_model_does_not_warn_without_a_carrier_cut(tmp_path: Path, failure: str) -> None:
    path = tmp_path / "network.yaml"
    path.write_text(NETWORK + failure)
    assert not read_model(path).warnings
