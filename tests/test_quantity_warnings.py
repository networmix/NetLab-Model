from pathlib import Path

from netlab_model import build_model, load_model, save_model


def test_quantity_warnings_use_sending_capacity_and_constant_scale(tmp_path: Path):
    model = build_model(
        {
            "units": {"rate": "Mb/s"},
            "network": {
                "nodes": {"A": {}, "B": {}, "C": {}},
                "links": {"wire": {"ends": ["A", "B"], "capacity": {"A": 10, "B": 100}}},
            },
            "demands": {
                "from_A": {"source": "A", "destination": "B", "rate": 6, "scale": 2},
                "from_B": {"source": "B", "destination": "A", "rate": 90},
                "from_C": {"source": "C", "destination": "A", "rate": 1},
            },
            "components": {"R": {"power": 7, "power_max": 6}, "P": {"power": 3}},
        }
    )
    observed = {warning.record: warning for warning in model.warnings}
    assert {(warning.record, warning.code) for warning in observed.values()} == {
        ("A", "traffic-exceeds-links"),
        ("C", "traffic-exceeds-links"),
        ("R", "power-max-below-power"),
    }
    assert (observed["A"].amount, observed["A"].limit, observed["A"].unit) == (12, 10, "Mb/s")
    assert observed["C"].limit == 0
    assert observed["R"].place.key_path == ("components", "R", "power_max")
    path = tmp_path / "saved.model"
    save_model(model, path)
    assert load_model(path).warnings == model.warnings
