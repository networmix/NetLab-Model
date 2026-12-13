"""Ensure the test suite exercises checkout sources."""

from pathlib import Path

import netlab_model

source = Path(__file__).resolve().parents[1] / "src"
assert netlab_model.__file__ is not None
loaded = Path(netlab_model.__file__).resolve()
assert loaded.is_relative_to(source), f"Imported netlab_model from {loaded}; expected it under {source}"
