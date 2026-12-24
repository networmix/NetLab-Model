"""The versions of an optional package that the metadata of an installed one asks for."""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib.metadata import Distribution, PackageNotFoundError, distribution
from importlib.util import find_spec
from pathlib import Path


@dataclass(frozen=True, slots=True)
class VersionMismatch:
    """An installed package that another installed one does not accept.

    `version` is that of the package that asks, `needed` its bounds, such as `>=0.7,<0.8`, and `installed`
    the version that is there instead.
    """

    version: str
    needed: str
    installed: str


def _release(version: str) -> tuple[int, ...]:
    """The numbers of a release without the zeros at its end, as 0.4 and 0.4.0 are one release.

    A build made before a release counts as the release.
    """
    numbers = re.match(r"\d+(\.\d+)*", version)
    assert numbers is not None
    release = [int(number) for number in numbers[0].split(".")]
    while release and not release[-1]:
        release.pop()
    return tuple(release)


def _name(text: str) -> str:
    return re.sub(r"[-_.]+", "-", text).lower()


def _pip_installed(module: str) -> Distribution | None:
    """The wheel that Python loads a package from, None for a source tree."""
    try:
        wheel = distribution(_name(module))
    except PackageNotFoundError:
        return None
    spec = find_spec(module)
    file = Path(str(wheel.locate_file(f"{module}/__init__.py")))
    if wheel.read_text("RECORD") is None or spec is None or spec.origin is None:
        return None
    return wheel if Path(spec.origin).resolve() == file.resolve() else None


def version_mismatch(package: str, neighbor: str) -> VersionMismatch | None:
    """Say which version of an optional `neighbor` the installed `package` needs, if another is installed.

    Both are names of importable packages, such as `netlab_sim`. pip can change an optional package alone, and
    `pip check` does not report it. The bounds are those that the metadata of `package` writes as `>=` and
    `<`. The answer is `None` if the versions fit, if either package runs from a source tree or is not
    installed, and if the metadata does not name the neighbor.
    """
    asking, other = _pip_installed(package), _pip_installed(neighbor)
    if asking is None or other is None:
        return None
    for needed in asking.requires or ():
        named = re.match(r"[\w.-]+", needed)
        if named is None or _name(named[0]) != _name(neighbor):
            continue
        bounds = dict(re.findall(r"(>=|<)\s*(\d+(?:\.\d+)*)", needed.partition(";")[0]))
        low, high, found = bounds.get(">="), bounds.get("<"), _release(other.version)
        if low is not None and found < _release(low) or high is not None and found >= _release(high):
            text = ",".join(f"{sign}{bounds[sign]}" for sign in (">=", "<") if sign in bounds)
            return VersionMismatch(asking.version, text, other.version)
    return None
